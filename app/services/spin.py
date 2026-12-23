from __future__ import annotations

import random
import secrets
from decimal import Decimal
from typing import Any

from app.db.pool import Database
from app.db.records import rows_to_dicts
from app.services.cache import RedisCache


class SpinService:
    def __init__(self, db: Database, cache: RedisCache):
        self.db = db
        self.cache = cache

    async def rewards(self) -> list[dict[str, Any]]:
        cache_key = self.cache.key("spin_rewards", "all")
        cached = await self.cache.get_json(cache_key)
        if cached is not None:
            return cached
        rows = await self.db.fetch("SELECT * FROM spin_rewards ORDER BY is_active DESC, probability DESC, name")
        items = rows_to_dicts(rows)
        await self.cache.set_json(cache_key, items, ttl=600)
        return items

    async def history(self, user_id: int, limit: int = 10) -> list[dict[str, Any]]:
        rows = await self.db.fetch(
            """
            SELECT *
            FROM spin_logs
            WHERE user_id = $1
            ORDER BY created_at DESC
            LIMIT $2
            """,
            user_id,
            limit,
        )
        return rows_to_dicts(rows)

    async def create_reward(
        self,
        name: str,
        reward_type: str,
        reward_value: str,
        probability: Decimal,
        daily_limit: int,
        cooldown_seconds: int,
        is_active: bool,
    ) -> dict[str, Any]:
        row = await self.db.fetchrow(
            """
            INSERT INTO spin_rewards (name, reward_type, reward_value, probability, daily_limit, cooldown_seconds, is_active)
            VALUES ($1, $2, $3, $4, $5, $6, $7)
            ON CONFLICT ((lower(name))) DO UPDATE
            SET reward_type = EXCLUDED.reward_type,
                reward_value = EXCLUDED.reward_value,
                probability = EXCLUDED.probability,
                daily_limit = EXCLUDED.daily_limit,
                cooldown_seconds = EXCLUDED.cooldown_seconds,
                is_active = EXCLUDED.is_active,
                updated_at = now()
            RETURNING *
            """,
            name.strip(),
            reward_type,
            reward_value.strip(),
            probability,
            max(0, daily_limit),
            max(0, cooldown_seconds),
            is_active,
        )
        await self.cache.delete(self.cache.key("spin_rewards", "all"))
        return dict(row)

    async def update_reward(
        self,
        reward_id: int,
        name: str,
        reward_type: str,
        reward_value: str,
        probability: Decimal,
        daily_limit: int,
        cooldown_seconds: int,
        is_active: bool,
    ) -> dict[str, Any]:
        row = await self.db.fetchrow(
            """
            UPDATE spin_rewards
            SET name = $2,
                reward_type = $3,
                reward_value = $4,
                probability = $5,
                daily_limit = $6,
                cooldown_seconds = $7,
                is_active = $8,
                updated_at = now()
            WHERE id = $1
            RETURNING *
            """,
            reward_id,
            name.strip(),
            reward_type,
            reward_value.strip(),
            probability,
            max(0, daily_limit),
            max(0, cooldown_seconds),
            is_active,
        )
        if not row:
            raise ValueError("Reward not found")
        await self.cache.delete(self.cache.key("spin_rewards", "all"))
        return dict(row)

    async def delete_reward(self, reward_id: int) -> None:
        await self.db.execute("DELETE FROM spin_rewards WHERE id = $1", reward_id)
        await self.cache.delete(self.cache.key("spin_rewards", "all"))

    async def spin(self, user_id: int) -> dict[str, Any]:
        async with self.db.transaction() as conn:
            await conn.fetchrow("SELECT id FROM users WHERE id = $1 FOR UPDATE", user_id)
            last_spin = await conn.fetchrow(
                """
                SELECT l.created_at, r.cooldown_seconds
                FROM spin_logs l
                LEFT JOIN spin_rewards r ON r.id = l.reward_id
                WHERE l.user_id = $1
                ORDER BY l.created_at DESC
                LIMIT 1
                """,
                user_id,
            )
            if last_spin:
                cooldown = int(last_spin["cooldown_seconds"] or 86400)
                remaining = await conn.fetchval(
                    "SELECT GREATEST(0, $1::int - EXTRACT(EPOCH FROM (now() - $2::timestamptz))::int)",
                    cooldown,
                    last_spin["created_at"],
                )
                if remaining and remaining > 0:
                    raise ValueError(f"Cooldown active. Try again in {remaining // 60 + 1} minutes.")
            rewards = await conn.fetch("SELECT * FROM spin_rewards WHERE is_active ORDER BY id")
            if not rewards:
                raise ValueError("No spin rewards are active")
            usage_rows = await conn.fetch(
                """
                SELECT reward_id, COUNT(*)::int AS used_count
                FROM spin_logs
                WHERE created_at >= CURRENT_DATE
                  AND created_at < CURRENT_DATE + INTERVAL '1 day'
                  AND reward_id IS NOT NULL
                GROUP BY reward_id
                """
            )
            used_by_reward = {row["reward_id"]: int(row["used_count"]) for row in usage_rows}
            eligible = []
            for reward in rewards:
                daily_limit = int(reward["daily_limit"] or 0)
                if daily_limit and used_by_reward.get(reward["id"], 0) >= daily_limit:
                    continue
                eligible.append(dict(reward))
            if not eligible:
                raise ValueError("Daily reward limit reached. Try again tomorrow.")
            total_weight = sum(float(item["probability"]) for item in eligible)
            if total_weight <= 0:
                reward = random.choice(eligible)
            else:
                pick = random.uniform(0, total_weight)
                cursor = 0.0
                reward = eligible[-1]
                for item in eligible:
                    cursor += float(item["probability"])
                    if pick <= cursor:
                        reward = item
                        break
            telegram_id: int | None = None
            await conn.execute(
                """
                INSERT INTO spin_logs (user_id, reward_id, reward_name, reward_type, reward_value)
                VALUES ($1, $2, $3, $4, $5)
                """,
                user_id,
                reward["id"],
                reward["name"],
                reward["reward_type"],
                reward["reward_value"],
            )
            awarded: dict[str, Any] = {}
            if reward["reward_type"] == "balance":
                amount = Decimal(str(reward["reward_value"])).quantize(Decimal("0.01"))
                user = await conn.fetchrow("SELECT * FROM users WHERE id = $1 FOR UPDATE", user_id)
                before = user["balance"]
                after = before + amount
                telegram_id = user["telegram_id"]
                await conn.execute("UPDATE users SET balance = $1, updated_at = now() WHERE id = $2", after, user_id)
                await conn.execute(
                    """
                    INSERT INTO transactions (user_id, type, amount, balance_before, balance_after, reference_type, description)
                    VALUES ($1, 'coupon', $2, $3, $4, 'spin', 'Lucky spin balance reward')
                    """,
                    user_id,
                    amount,
                    before,
                    after,
                )
                awarded["amount"] = amount
                awarded["balance_after"] = after
            elif reward["reward_type"] in {"coupon", "discount"}:
                code = f"SPIN-{secrets.token_hex(3).upper()}"
                value = Decimal(str(reward["reward_value"] or "0")).quantize(Decimal("0.01"))
                coupon_type = "percent" if reward["reward_type"] == "discount" else "fixed"
                await conn.execute(
                    """
                    INSERT INTO coupons (code, coupon_type, value, max_uses, per_user_limit, is_active)
                    VALUES ($1, $2, $3, 1, 1, true)
                    """,
                    code,
                    coupon_type,
                    value,
                )
                awarded["coupon_code"] = code
        if telegram_id:
            await self.cache.delete(
                self.cache.key("user", telegram_id),
                self.cache.key("user", "telegram", telegram_id),
                self.cache.key("profile", user_id),
                self.cache.key("reseller", "dashboard", user_id),
            )
        await self.cache.delete_pattern(self.cache.key("transaction_history", user_id, "*"))
        return reward | {"awarded": awarded}

    async def dashboard_counts(self) -> dict[str, Any]:
        row = await self.db.fetchrow(
            """
            SELECT
                COUNT(*)::int AS total_spins,
                COUNT(*) FILTER (WHERE created_at::date = CURRENT_DATE)::int AS spins_today
            FROM spin_logs
            """
        )
        return dict(row) if row else {"total_spins": 0, "spins_today": 0}
