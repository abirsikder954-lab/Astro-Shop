from __future__ import annotations

import asyncio
import json
import secrets
from decimal import Decimal
from typing import Any

from app.core.config import Settings
from app.db.pool import Database
from app.db.records import row_to_dict, rows_to_dicts
from app.services.cache import RedisCache


class UserService:
    def __init__(self, db: Database, cache: RedisCache, settings: Settings):
        self.db = db
        self.cache = cache
        self.settings = settings

    @staticmethod
    def _referral_code(telegram_id: int) -> str:
        suffix = secrets.token_hex(2).upper()
        return f"R{telegram_id}{suffix}"

    def _telegram_cache_keys(self, telegram_id: int) -> tuple[str, str]:
        return self.cache.key("user", "telegram", telegram_id), self.cache.key("user", telegram_id)

    async def _decimal_setting(self, key: str, default: Decimal) -> Decimal:
        value = await self.db.fetchval("SELECT value FROM settings WHERE key = $1", key)
        if value is None:
            return default
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except json.JSONDecodeError:
                pass
        return Decimal(str(value)).quantize(Decimal("0.01"))

    async def upsert_from_telegram(self, telegram_user: Any, referral_code: str | None = None) -> dict[str, Any]:
        referrer_id: int | None = None
        if referral_code:
            referrer_id = await self.db.fetchval(
                "SELECT id FROM users WHERE referral_code = $1 AND telegram_id <> $2",
                referral_code.upper(),
                telegram_user.id,
            )

        user = await self.db.fetchrow(
            """
            INSERT INTO users (
                telegram_id, username, first_name, last_name, referral_code, referred_by, last_seen_at
            )
            VALUES ($1, $2, $3, $4, $5, $6, now())
            ON CONFLICT (telegram_id) DO UPDATE
            SET username = EXCLUDED.username,
                first_name = EXCLUDED.first_name,
                last_name = EXCLUDED.last_name,
                last_seen_at = now(),
                updated_at = now()
            RETURNING *
            """,
            telegram_user.id,
            telegram_user.username,
            telegram_user.first_name,
            telegram_user.last_name,
            self._referral_code(telegram_user.id),
            referrer_id,
        )
        result = row_to_dict(user)
        if result and referrer_id and result["referred_by"] == referrer_id:
            bonus = await self._decimal_setting("referral.bonus", self.settings.referral_bonus)
            await self.db.execute(
                """
                INSERT INTO referrals (referrer_id, referred_id, bonus_amount, status)
                VALUES ($1, $2, $3, 'pending')
                ON CONFLICT (referred_id) DO NOTHING
                """,
                referrer_id,
                result["id"],
                bonus,
            )
        if result:
            new_key, old_key = self._telegram_cache_keys(result["telegram_id"])
            await self.cache.set_json(new_key, result, ttl=30)
            await self.cache.delete(old_key)
        return result or {}

    async def get_by_id(self, user_id: int) -> dict[str, Any] | None:
        return row_to_dict(await self.db.fetchrow("SELECT * FROM users WHERE id = $1", user_id))

    async def get_by_telegram_id(self, telegram_id: int) -> dict[str, Any] | None:
        cache_key, old_key = self._telegram_cache_keys(telegram_id)
        cached = await self.cache.get_json(cache_key)
        if cached is not None:
            return cached
        cached = await self.cache.get_json(old_key)
        if cached is not None:
            await self.cache.set_json(cache_key, cached, ttl=30)
            await self.cache.delete(old_key)
            return cached
        user = row_to_dict(await self.db.fetchrow("SELECT * FROM users WHERE telegram_id = $1", telegram_id))
        if user:
            await self.cache.set_json(cache_key, user, ttl=30)
        return user

    async def verify_phone(self, user_id: int, phone_number: str, country: str) -> dict[str, Any]:
        user = await self.db.fetchrow(
            """
            UPDATE users
            SET phone_number = $1,
                phone_country = $2,
                phone_verified = true,
                phone_verified_at = now(),
                updated_at = now()
            WHERE id = $3
            RETURNING *
            """,
            phone_number,
            country,
            user_id,
        )
        result = row_to_dict(user)
        if not result:
            raise ValueError("User not found")
        cache_key, old_key = self._telegram_cache_keys(int(result["telegram_id"]))
        await self.cache.set_json(cache_key, result, ttl=30)
        await self.cache.delete(old_key)
        return result

    async def search(self, query: str, limit: int = 30) -> list[dict[str, Any]]:
        q = query.strip()
        if not q:
            rows = await self.db.fetch("SELECT * FROM users ORDER BY created_at DESC LIMIT $1", limit)
        elif q.isdigit():
            rows = await self.db.fetch(
                """
                SELECT * FROM users
                WHERE telegram_id = $1 OR id = $1
                ORDER BY created_at DESC
                LIMIT $2
                """,
                int(q),
                limit,
            )
        else:
            rows = await self.db.fetch(
                """
                SELECT * FROM users
                WHERE username ILIKE $1 OR first_name ILIKE $1 OR last_name ILIKE $1
                ORDER BY created_at DESC
                LIMIT $2
                """,
                f"%{q.lstrip('@')}%",
                limit,
            )
        return rows_to_dicts(rows)

    async def admin_users_page(
        self,
        query: str = "",
        *,
        balance_only: bool = False,
        page: int = 1,
        page_size: int = 25,
    ) -> dict[str, Any]:
        search = query.strip()
        page = max(1, int(page))
        page_size = max(10, min(int(page_size), 50))
        offset = (page - 1) * page_size
        columns = """
            id, telegram_id, username, first_name, last_name, balance,
            is_banned, created_at, last_seen_at
        """
        balance_filter = "balance > 0" if balance_only else "true"
        order_by = "balance DESC, id DESC" if balance_only else "created_at DESC, id DESC"

        if not search:
            count_sql = f"SELECT COUNT(*)::int FROM users WHERE {balance_filter}"
            rows_sql = f"""
                SELECT {columns}
                FROM users
                WHERE {balance_filter}
                ORDER BY {order_by}
                LIMIT $1 OFFSET $2
            """
            total_value, rows = await asyncio.gather(
                self.db.fetchval(count_sql),
                self.db.fetch(rows_sql, page_size, offset),
            )
        elif search.isdigit():
            lookup = int(search)
            count_sql = f"""
                SELECT COUNT(*)::int
                FROM users
                WHERE {balance_filter} AND (telegram_id = $1 OR id = $1)
            """
            rows_sql = f"""
                SELECT {columns}
                FROM users
                WHERE {balance_filter} AND (telegram_id = $1 OR id = $1)
                ORDER BY {order_by}
                LIMIT $2 OFFSET $3
            """
            total_value, rows = await asyncio.gather(
                self.db.fetchval(count_sql, lookup),
                self.db.fetch(rows_sql, lookup, page_size, offset),
            )
        else:
            pattern = f"%{search.lstrip('@')}%"
            count_sql = f"""
                SELECT COUNT(*)::int
                FROM users
                WHERE {balance_filter}
                  AND (username ILIKE $1 OR first_name ILIKE $1 OR last_name ILIKE $1)
            """
            rows_sql = f"""
                SELECT {columns}
                FROM users
                WHERE {balance_filter}
                  AND (username ILIKE $1 OR first_name ILIKE $1 OR last_name ILIKE $1)
                ORDER BY {order_by}
                LIMIT $2 OFFSET $3
            """
            total_value, rows = await asyncio.gather(
                self.db.fetchval(count_sql, pattern),
                self.db.fetch(rows_sql, pattern, page_size, offset),
            )

        total = int(total_value or 0)
        return {
            "items": rows_to_dicts(rows),
            "total": total,
            "page": page,
            "page_size": page_size,
            "pages": max(1, (total + page_size - 1) // page_size),
            "balance_only": bool(balance_only),
        }

    async def transactions(self, user_id: int, limit: int = 10) -> list[dict[str, Any]]:
        rows = await self.db.fetch(
            """
            SELECT * FROM transactions
            WHERE user_id = $1
            ORDER BY created_at DESC
            LIMIT $2
            """,
            user_id,
            limit,
        )
        return rows_to_dicts(rows)

    async def account_summary(self, user_id: int) -> dict[str, Any]:
        cache_key = self.cache.key("user", "account_summary", user_id)
        cached = await self.cache.get_json(cache_key)
        if cached is not None:
            return cached
        row = await self.db.fetchrow(
            """
            SELECT
                COALESCE((SELECT COUNT(*) FROM orders WHERE user_id = $1), 0)::int AS total_orders,
                COALESCE((SELECT SUM(amount) FROM topups WHERE user_id = $1 AND status = 'approved'), 0)::numeric AS total_deposits
            """,
            user_id,
        )
        summary = dict(row) if row else {"total_orders": 0, "total_deposits": 0}
        await self.cache.set_json(cache_key, summary, ttl=60)
        return summary

    async def admin_adjust_balance(
        self,
        user_id: int,
        amount: Decimal,
        admin_id: int | None,
        description: str,
    ) -> dict[str, Any]:
        async with self.db.transaction() as conn:
            user = await conn.fetchrow("SELECT * FROM users WHERE id = $1 FOR UPDATE", user_id)
            if not user:
                raise ValueError("User not found")
            before = user["balance"]
            after = before + amount
            if after < 0:
                raise ValueError("Balance cannot be negative")
            updated = await conn.fetchrow(
                "UPDATE users SET balance = $1, updated_at = now() WHERE id = $2 RETURNING *",
                after,
                user_id,
            )
            await conn.execute(
                """
                INSERT INTO transactions (
                    user_id, type, amount, balance_before, balance_after, reference_type,
                    reference_id, description, created_by_admin_id
                )
                VALUES ($1, 'admin_adjustment', $2, $3, $4, 'admin', $5, $6, $7)
                """,
                user_id,
                amount,
                before,
                after,
                admin_id,
                description,
                admin_id,
            )
        await self.cache.delete(
            *self._telegram_cache_keys(updated["telegram_id"]),
            self.cache.key("user", "account_summary", user_id),
            self.cache.key("profile", user_id),
            self.cache.key("reseller", "dashboard", user_id),
        )
        await self.cache.delete_pattern(self.cache.key("transaction_history", user_id, "*"))
        return dict(updated)

    async def set_ban(self, user_id: int, is_banned: bool, reason: str | None = None) -> None:
        row = await self.db.fetchrow(
            "UPDATE users SET is_banned = $1, ban_reason = $2, updated_at = now() WHERE id = $3 RETURNING telegram_id",
            is_banned,
            reason,
            user_id,
        )
        if row:
            await self.cache.delete(
                *self._telegram_cache_keys(row["telegram_id"]),
                self.cache.key("reseller", "access", user_id),
                self.cache.key("reseller", "dashboard", user_id),
            )

    async def dashboard_counts(self) -> dict[str, Any]:
        row = await self.db.fetchrow(
            """
            SELECT
                COUNT(*)::int AS total_users,
                COUNT(*) FILTER (WHERE last_seen_at >= now() - interval '7 days')::int AS active_users,
                COUNT(*) FILTER (WHERE is_banned)::int AS banned_users
            FROM users
            """
        )
        return dict(row) if row else {"total_users": 0, "active_users": 0, "banned_users": 0}
