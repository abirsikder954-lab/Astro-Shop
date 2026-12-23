from __future__ import annotations

from decimal import Decimal
from typing import Any

import asyncpg

from app.db.pool import Database
from app.db.records import row_to_dict, rows_to_dicts
from app.services.cache import RedisCache


class CouponService:
    def __init__(self, db: Database, cache: RedisCache):
        self.db = db
        self.cache = cache

    async def get_by_code(self, code: str) -> dict[str, Any] | None:
        return row_to_dict(
            await self.db.fetchrow(
                """
                SELECT * FROM coupons
                WHERE upper(code) = upper($1)
                  AND is_active
                  AND (expires_at IS NULL OR expires_at > now())
                """,
                code.strip(),
            )
        )

    async def validate_for_order(
        self,
        conn: asyncpg.Connection,
        user_id: int,
        code: str | None,
        subtotal: Decimal,
    ) -> tuple[dict[str, Any] | None, Decimal]:
        if not code:
            return None, Decimal("0.00")
        coupon = await conn.fetchrow(
            """
            SELECT * FROM coupons
            WHERE upper(code) = upper($1)
              AND is_active
              AND coupon_type IN ('fixed', 'percent')
              AND (expires_at IS NULL OR expires_at > now())
            FOR UPDATE
            """,
            code.strip(),
        )
        if not coupon:
            raise ValueError("Invalid or expired coupon")
        if coupon["max_uses"] is not None and coupon["used_count"] >= coupon["max_uses"]:
            raise ValueError("Coupon usage limit reached")
        if coupon["min_order_amount"] and subtotal < coupon["min_order_amount"]:
            raise ValueError(f"Minimum order amount is {coupon['min_order_amount']}")
        used_by_user = await conn.fetchval(
            """
            SELECT COUNT(*) FROM coupon_redemptions
            WHERE user_id = $1 AND coupon_id = $2
            """,
            user_id,
            coupon["id"],
        )
        if used_by_user >= coupon["per_user_limit"]:
            raise ValueError("You already used this coupon")
        discount = self.calculate_discount(dict(coupon), subtotal)
        return dict(coupon), discount

    @staticmethod
    def calculate_discount(coupon: dict[str, Any], subtotal: Decimal) -> Decimal:
        value = Decimal(coupon["value"])
        if coupon["coupon_type"] == "percent":
            discount = subtotal * value / Decimal("100")
        elif coupon["coupon_type"] == "fixed":
            discount = value
        else:
            discount = Decimal("0.00")
        return min(discount.quantize(Decimal("0.01")), subtotal)

    async def redeem_balance_coupon(self, user_id: int, code: str) -> Decimal:
        telegram_id: int | None = None
        async with self.db.transaction() as conn:
            coupon = await conn.fetchrow(
                """
                SELECT * FROM coupons
                WHERE upper(code) = upper($1)
                  AND is_active
                  AND coupon_type = 'balance'
                  AND (expires_at IS NULL OR expires_at > now())
                FOR UPDATE
                """,
                code.strip(),
            )
            if not coupon:
                raise ValueError("Invalid or expired redeem code")
            if coupon["max_uses"] is not None and coupon["used_count"] >= coupon["max_uses"]:
                raise ValueError("Redeem code usage limit reached")
            used_by_user = await conn.fetchval(
                "SELECT COUNT(*) FROM coupon_redemptions WHERE user_id = $1 AND coupon_id = $2",
                user_id,
                coupon["id"],
            )
            if used_by_user >= coupon["per_user_limit"]:
                raise ValueError("You already used this code")
            user = await conn.fetchrow("SELECT * FROM users WHERE id = $1 FOR UPDATE", user_id)
            if not user or user["is_banned"]:
                raise ValueError("Account unavailable")
            telegram_id = user["telegram_id"]
            amount = Decimal(coupon["value"]).quantize(Decimal("0.01"))
            before = user["balance"]
            after = before + amount
            await conn.execute("UPDATE users SET balance = $1, updated_at = now() WHERE id = $2", after, user_id)
            await conn.execute("UPDATE coupons SET used_count = used_count + 1 WHERE id = $1", coupon["id"])
            redemption_id = await conn.fetchval(
                """
                INSERT INTO coupon_redemptions (user_id, coupon_id, discount_amount)
                VALUES ($1, $2, $3)
                RETURNING id
                """,
                user_id,
                coupon["id"],
                amount,
            )
            await conn.execute(
                """
                INSERT INTO transactions (
                    user_id, type, amount, balance_before, balance_after,
                    reference_type, reference_id, description
                )
                VALUES ($1, 'coupon', $2, $3, $4, 'coupon_redemption', $5, $6)
                """,
                user_id,
                amount,
                before,
                after,
                redemption_id,
                f"Redeem code {coupon['code']}",
            )
        if telegram_id is not None:
            await self.cache.delete(
                self.cache.key("user", telegram_id),
                self.cache.key("user", "telegram", telegram_id),
                self.cache.key("profile", user_id),
                self.cache.key("reseller", "dashboard", user_id),
            )
            await self.cache.delete_pattern(self.cache.key("transaction_history", user_id, "*"))
        return amount

    async def list_admin(self) -> list[dict[str, Any]]:
        rows = await self.db.fetch("SELECT * FROM coupons ORDER BY created_at DESC")
        return rows_to_dicts(rows)

    async def create(
        self,
        code: str,
        coupon_type: str,
        value: Decimal,
        max_uses: int | None,
        per_user_limit: int,
        expires_at: Any = None,
        min_order_amount: Decimal = Decimal("0.00"),
    ) -> dict[str, Any]:
        row = await self.db.fetchrow(
            """
            INSERT INTO coupons (code, coupon_type, value, max_uses, per_user_limit, expires_at, min_order_amount)
            VALUES (upper($1), $2, $3, $4, $5, $6, $7)
            RETURNING *
            """,
            code.strip(),
            coupon_type,
            value,
            max_uses,
            per_user_limit,
            expires_at,
            min_order_amount,
        )
        return dict(row)

    async def disable(self, coupon_id: int) -> None:
        await self.db.execute("UPDATE coupons SET is_active = false, updated_at = now() WHERE id = $1", coupon_id)
