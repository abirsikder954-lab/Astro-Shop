from __future__ import annotations

import json
import logging
from decimal import Decimal
from typing import Any

import asyncpg

from app.core.config import Settings
from app.db.pool import Database
from app.db.records import rows_to_dicts
from app.services.cache import RedisCache

logger = logging.getLogger(__name__)


class ReferralService:
    def __init__(self, db: Database, cache: RedisCache, settings: Settings):
        self.db = db
        self.cache = cache
        self.settings = settings

    @staticmethod
    async def _decimal_setting(conn: asyncpg.Connection, key: str, default: Decimal) -> Decimal:
        value = await conn.fetchval("SELECT value FROM settings WHERE key = $1", key)
        if value is None:
            return default
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except json.JSONDecodeError:
                pass
        return Decimal(str(value)).quantize(Decimal("0.01"))

    async def stats(self, user_id: int) -> dict[str, Any]:
        cache_key = self.cache.key("user", "referral_summary", user_id)
        cached = await self.cache.get_json(cache_key)
        if cached is not None:
            return cached
        row = await self.db.fetchrow(
            """
            SELECT
                COUNT(*)::int AS total_referrals,
                COUNT(*) FILTER (WHERE status = 'rewarded')::int AS rewarded_referrals,
                COALESCE(SUM(bonus_amount) FILTER (WHERE status = 'rewarded'), 0)::numeric AS earned_bonus
            FROM referrals
            WHERE referrer_id = $1
            """,
            user_id,
        )
        recent = await self.db.fetch(
            """
            SELECT r.*, u.telegram_id, u.username, u.first_name
            FROM referrals r
            JOIN users u ON u.id = r.referred_id
            WHERE r.referrer_id = $1
            ORDER BY r.created_at DESC
            LIMIT 10
            """,
            user_id,
        )
        result = {"summary": dict(row) if row else {}, "recent": rows_to_dicts(recent)}
        await self.cache.set_json(cache_key, result, ttl=60)
        return result

    async def reward_referrer_once(
        self,
        conn: asyncpg.Connection,
        referred_user_id: int,
        reference_type: str,
        reference_id: int,
    ) -> dict[str, Any] | None:
        referral = await conn.fetchrow(
            """
            SELECT * FROM referrals
            WHERE referred_id = $1 AND status = 'pending'
            FOR UPDATE
            """,
            referred_user_id,
        )
        if not referral:
            return None
        if reference_type == "topup":
            minimum = await self._decimal_setting(conn, "referral.minimum_deposit", Decimal("0.00"))
            topup_amount = await conn.fetchval("SELECT amount FROM topups WHERE id = $1", reference_id)
            if topup_amount is None or topup_amount < minimum:
                return None
        referrer = await conn.fetchrow("SELECT * FROM users WHERE id = $1 FOR UPDATE", referral["referrer_id"])
        if not referrer or referrer["is_banned"]:
            return None
        before = referrer["balance"]
        bonus = referral["bonus_amount"]
        after = before + bonus
        await conn.execute(
            """
            UPDATE users
            SET balance = $1,
                referral_bonus_earned = referral_bonus_earned + $2,
                updated_at = now()
            WHERE id = $3
            """,
            after,
            bonus,
            referrer["id"],
        )
        await conn.execute(
            """
            UPDATE referrals
            SET status = 'rewarded', rewarded_at = now(), trigger_reference_type = $1, trigger_reference_id = $2
            WHERE id = $3
            """,
            reference_type,
            reference_id,
            referral["id"],
        )
        await conn.execute(
            """
            INSERT INTO transactions (
                user_id, type, amount, balance_before, balance_after, reference_type, reference_id, description
            )
            VALUES ($1, 'referral_bonus', $2, $3, $4, $5, $6, 'Referral bonus')
            """,
            referrer["id"],
            bonus,
            before,
            after,
            reference_type,
            reference_id,
        )
        try:
            await self.cache.delete(self.cache.key("user", "referral_summary", referrer["id"]))
            await self.cache.delete(self.cache.key("reseller", "dashboard", referrer["id"]))
            await self.cache.delete_pattern(self.cache.key("transaction_history", referrer["id"], "*"))
        except Exception as exc:
            logger.warning(
                "REFERRAL_CACHE_INVALIDATION_FAILED user_id=%s error=%s",
                referrer["id"],
                type(exc).__name__,
            )
        return {
            "referrer_id": referrer["id"],
            "telegram_id": referrer["telegram_id"],
            "bonus": bonus,
            "balance_after": after,
        }
