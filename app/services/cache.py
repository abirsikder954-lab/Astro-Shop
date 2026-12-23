from __future__ import annotations

import json
import logging
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import redis.asyncio as redis

from app.core.config import Settings
from app.core.perf import add_perf_time, perf_counter

logger = logging.getLogger(__name__)


def _json_default(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime | date):
        return value.isoformat()
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


class RedisCache:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.client: redis.Redis | None = None

    async def connect(self) -> None:
        self.client = redis.from_url(self.settings.redis_dsn, decode_responses=True)
        await self.client.ping()

    async def close(self) -> None:
        if self.client is not None:
            await self.client.aclose()
            self.client = None

    def key(self, *parts: object) -> str:
        cleaned = ":".join(str(part).strip(":") for part in parts)
        return f"{self.settings.redis_key_prefix}:{cleaned}"

    async def get_json(self, key: str) -> Any | None:
        start = perf_counter()
        if self.client is None:
            logger.debug("REDIS_CACHE_MISS key=%s reason=disabled", key)
            add_perf_time("cache_ms", start)
            return None
        try:
            raw = await self.client.get(key)
            logger.debug("REDIS_CACHE_%s key=%s", "HIT" if raw else "MISS", key)
            return json.loads(raw) if raw else None
        finally:
            add_perf_time("cache_ms", start)

    async def set_json(self, key: str, value: Any, ttl: int = 600) -> None:
        if self.client is None:
            return
        start = perf_counter()
        try:
            await self.client.set(key, json.dumps(value, default=_json_default), ex=ttl)
            logger.debug("REDIS_CACHE_SET key=%s ttl=%s", key, ttl)
        finally:
            add_perf_time("cache_ms", start)

    async def set_json_many(self, values: dict[str, Any], ttl: int = 600) -> None:
        if self.client is None or not values:
            return
        start = perf_counter()
        try:
            async with self.client.pipeline(transaction=False) as pipe:
                for key, value in values.items():
                    pipe.set(key, json.dumps(value, default=_json_default), ex=ttl)
                await pipe.execute()
            logger.debug("REDIS_CACHE_SET_MANY count=%s ttl=%s", len(values), ttl)
        finally:
            add_perf_time("cache_ms", start)

    async def delete(self, *keys: str) -> None:
        if self.client is None or not keys:
            return
        start = perf_counter()
        try:
            await self.client.delete(*keys)
        finally:
            add_perf_time("cache_ms", start)

    async def delete_pattern(self, pattern: str) -> None:
        if self.client is None:
            return
        start = perf_counter()
        cursor = 0
        try:
            while True:
                cursor, keys = await self.client.scan(cursor=cursor, match=pattern, count=100)
                if keys:
                    await self.client.delete(*keys)
                if cursor == 0:
                    break
        finally:
            add_perf_time("cache_ms", start)
