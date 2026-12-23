from __future__ import annotations

import json
from typing import Any

from app.core.config import Settings
from app.db.pool import Database
from app.db.records import rows_to_dicts
from app.services.cache import RedisCache


class BroadcastService:
    def __init__(self, db: Database, cache: RedisCache, settings: Settings):
        self.db = db
        self.cache = cache
        self.settings = settings

    async def _target_total(self, target: str, user_ids: list[int]) -> int:
        if target == "all":
            return int(
                await self.db.fetchval(
                    "SELECT COUNT(*)::int FROM users WHERE NOT is_banned AND telegram_id IS NOT NULL"
                )
                or 0
            )
        if not user_ids:
            return 0
        return int(
            await self.db.fetchval(
                """
                SELECT COUNT(*)::int
                FROM users
                WHERE id = ANY($1::bigint[])
                  AND NOT is_banned
                  AND telegram_id IS NOT NULL
                """,
                user_ids,
            )
            or 0
        )

    async def _insert_log(
        self,
        *,
        admin_id: int | None,
        target: str,
        total: int,
        payload: dict[str, Any],
        source_chat_id: int | None = None,
        source_message_id: int | None = None,
        idempotency_key: str | None = None,
    ) -> int:
        log_id = await self.db.fetchval(
            """
            INSERT INTO broadcast_logs (
                admin_id, target, total, payload, status,
                source_chat_id, source_message_id, idempotency_key
            )
            VALUES ($1, $2, $3, $4::jsonb, 'queued', $5, $6, $7)
            ON CONFLICT (idempotency_key) WHERE idempotency_key IS NOT NULL
            DO UPDATE SET updated_at = broadcast_logs.updated_at
            RETURNING id
            """,
            admin_id,
            target,
            total,
            json.dumps(payload),
            source_chat_id,
            source_message_id,
            idempotency_key,
        )
        return int(log_id)

    async def _queue(self, broadcast_id: int) -> None:
        if self.cache.client is None:
            raise RuntimeError("Redis is not connected")
        await self.cache.client.rpush(
            self.cache.key("broadcast_queue"),
            json.dumps({"broadcast_id": broadcast_id}),
        )

    async def create(
        self,
        text: str,
        target: str = "all",
        user_ids: list[int] | None = None,
        admin_id: int | None = None,
    ) -> int:
        target_user_ids = user_ids or []
        total = await self._target_total(target, target_user_ids)
        log_id = await self._insert_log(
            admin_id=admin_id,
            target=target,
            total=total,
            payload={"text": text, "user_ids": target_user_ids},
        )
        await self._queue(log_id)
        return log_id

    async def create_copy(
        self,
        *,
        source_chat_id: int,
        source_message_id: int,
        target: str = "all",
        user_ids: list[int] | None = None,
        admin_id: int | None = None,
    ) -> int:
        target_user_ids = user_ids or []
        total = await self._target_total(target, target_user_ids)
        idempotency_key = f"copy:{admin_id}:{source_chat_id}:{source_message_id}:{target}:{','.join(map(str, target_user_ids))}"
        log_id = await self._insert_log(
            admin_id=admin_id,
            target=target,
            total=total,
            payload={"user_ids": target_user_ids, "mode": "copy"},
            source_chat_id=source_chat_id,
            source_message_id=source_message_id,
            idempotency_key=idempotency_key,
        )
        await self._queue(log_id)
        return log_id

    async def next_job(self) -> dict[str, Any] | None:
        if self.cache.client is None:
            return None
        raw = await self.cache.client.blpop(self.cache.key("broadcast_queue"), timeout=5)
        if not raw:
            return None
        _, payload = raw
        return json.loads(payload)

    async def get_log(self, broadcast_id: int) -> dict[str, Any] | None:
        row = await self.db.fetchrow("SELECT * FROM broadcast_logs WHERE id = $1", broadcast_id)
        if not row:
            return None
        item = dict(row)
        payload = item.get("payload")
        if isinstance(payload, str):
            item["payload"] = json.loads(payload)
        return item

    async def target_page(self, broadcast_id: int, *, last_user_id: int = 0, limit: int = 100) -> list[dict[str, Any]]:
        log = await self.get_log(broadcast_id)
        if not log:
            return []
        payload = log.get("payload") or {}
        user_ids = [int(item) for item in payload.get("user_ids", []) if str(item).isdigit()]
        if log["target"] == "all":
            rows = await self.db.fetch(
                """
                SELECT id, telegram_id
                FROM users
                WHERE id > $1
                  AND NOT is_banned
                  AND telegram_id IS NOT NULL
                ORDER BY id
                LIMIT $2
                """,
                last_user_id,
                limit,
            )
        else:
            rows = await self.db.fetch(
                """
                SELECT id, telegram_id
                FROM users
                WHERE id > $1
                  AND id = ANY($3::bigint[])
                  AND NOT is_banned
                  AND telegram_id IS NOT NULL
                ORDER BY id
                LIMIT $2
                """,
                last_user_id,
                limit,
                user_ids,
            )
        return rows_to_dicts(rows)

    async def mark_running(self, broadcast_id: int) -> None:
        await self.db.execute(
            """
            UPDATE broadcast_logs
            SET status = 'running',
                started_at = COALESCE(started_at, now()),
                updated_at = now()
            WHERE id = $1
              AND status IN ('queued', 'running')
            """,
            broadcast_id,
        )

    async def mark_failed(self, broadcast_id: int) -> None:
        await self.db.execute(
            """
            UPDATE broadcast_logs
            SET status = 'failed', completed_at = COALESCE(completed_at, now()), updated_at = now()
            WHERE id = $1
            """,
            broadcast_id,
        )

    async def claim_delivery(self, broadcast_id: int, user: dict[str, Any]) -> bool:
        claimed = await self.db.fetchval(
            """
            INSERT INTO broadcast_deliveries (broadcast_id, user_id, telegram_id, status)
            VALUES ($1, $2, $3, 'pending')
            ON CONFLICT (broadcast_id, user_id) DO NOTHING
            RETURNING id
            """,
            broadcast_id,
            user["id"],
            user["telegram_id"],
        )
        return claimed is not None

    async def increment(
        self,
        broadcast_id: int,
        *,
        sent: int = 0,
        failed: int = 0,
        blocked: int = 0,
        failed_user: dict[str, Any] | None = None,
    ) -> None:
        failed_payload = json.dumps([failed_user]) if failed_user else "[]"
        await self.db.execute(
            """
            UPDATE broadcast_logs
            SET sent = sent + $2,
                failed = failed + $3,
                blocked = blocked + $4,
                failed_users = failed_users || $5::jsonb,
                updated_at = now()
            WHERE id = $1
            """,
            broadcast_id,
            sent,
            failed,
            blocked,
            failed_payload,
        )

    async def mark_delivery(
        self,
        broadcast_id: int,
        user: dict[str, Any],
        *,
        status: str,
        error: str | None = None,
    ) -> None:
        await self.db.execute(
            """
            UPDATE broadcast_deliveries
            SET status = $3,
                error = $4,
                delivered_at = CASE WHEN $3 = 'delivered' THEN now() ELSE delivered_at END,
                updated_at = now()
            WHERE broadcast_id = $1 AND user_id = $2
            """,
            broadcast_id,
            user["id"],
            status,
            (error or "")[:500] or None,
        )

    async def finish(self, broadcast_id: int) -> None:
        await self.db.execute(
            """
            UPDATE broadcast_logs
            SET status = 'finished',
                finished_at = now(),
                completed_at = now(),
                updated_at = now()
            WHERE id = $1
            """,
            broadcast_id,
        )

    async def list_logs(self, limit: int = 30) -> list[dict[str, Any]]:
        rows = await self.db.fetch("SELECT * FROM broadcast_logs ORDER BY created_at DESC LIMIT $1", limit)
        return rows_to_dicts(rows)
