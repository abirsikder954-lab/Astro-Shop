from __future__ import annotations

import json
from typing import Any

from app.db.pool import Database
from app.db.records import rows_to_dicts
from app.services.cache import RedisCache


class SettingsService:
    def __init__(self, db: Database, cache: RedisCache):
        self.db = db
        self.cache = cache

    async def get(self, key: str, default: Any = None, *, ttl: int = 300) -> Any:
        cache_key = self.cache.key("settings", key)
        cached = await self.cache.get_json(cache_key)
        if cached is not None:
            return cached
        value = await self.db.fetchval("SELECT value FROM settings WHERE key = $1", key)
        if value is None:
            return default
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except json.JSONDecodeError:
                pass
        await self.cache.set_json(cache_key, value, ttl=ttl)
        return value

    async def all(self) -> list[dict[str, Any]]:
        rows = await self.db.fetch("SELECT key, value, description, updated_at FROM settings ORDER BY key")
        return rows_to_dicts(rows)

    async def warm(self) -> None:
        for item in await self.all():
            await self.cache.set_json(
                self.cache.key("settings", item["key"]),
                item["value"],
                ttl=10 if item["key"] == "maintenance_mode" else 300,
            )

    async def set(self, key: str, value: Any, description: str | None = None) -> None:
        await self.db.execute(
            """
            INSERT INTO settings (key, value, description)
            VALUES ($1, $2::jsonb, $3)
            ON CONFLICT (key) DO UPDATE
            SET value = EXCLUDED.value,
                description = COALESCE(EXCLUDED.description, settings.description),
                updated_at = now()
            """,
            key,
            json.dumps(value),
            description,
        )
        await self.cache.delete(self.cache.key("settings", key))

    async def maintenance_enabled(self) -> bool:
        value = await self.get("maintenance_mode", False, ttl=10)
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return bool(value)
        return str(value).strip().casefold() in {"1", "true", "yes", "on", "enabled"}

    async def set_maintenance_enabled(self, enabled: bool) -> None:
        await self.set(
            "maintenance_mode",
            bool(enabled),
            "When true, normal users are temporarily blocked from store actions.",
        )
