from __future__ import annotations

import secrets
import logging
from decimal import Decimal
from typing import Any

import asyncpg

from app.core.config import Settings
from app.db.pool import Database
from app.db.records import rows_to_dicts
from app.services.cache import RedisCache
from app.services.coupons import CouponService
from app.services.products import ProductService
from app.services.referrals import ReferralService
from app.services.resellers import ResellerService
from app.services.stars import StarsPaymentService
from app.services.ranger import RangerService, RangerError

logger = logging.getLogger(__name__)


class OrderService:
    def __init__(
        self,
        db: Database,
        cache: RedisCache,
        settings: Settings,
        products: ProductService,
        coupons: CouponService,
        referrals: ReferralService,
        resellers: ResellerService,
        stars: StarsPaymentService,
        ranger: RangerService,
    ):
        self.db = db
        self.cache = cache
        self.settings = settings
        self.products = products
        self.coupons = coupons
        self.referrals = referrals
        self.resellers = resellers
        self.stars = stars
        self.ranger = ranger

    @staticmethod
    def _quantity(value: int) -> int:
        quantity = int(value)
        if quantity < 1 or quantity > 50:
            raise ValueError("Quantity must be between 1 and 50")
        return quantity

    async def _invalidate_user_order_cache(self, user_id: int, telegram_id: int | None = None) -> None:
        await self.cache.delete_pattern(self.cache.key("orders", "history", user_id, "*"))
        await self.cache.delete_pattern(self.cache.key("transaction_history", user_id, "*"))
        await self.cache.delete(self.cache.key("user", "account_summary", user_id))
        await self.cache.delete(self.cache.key("profile", user_id))
        await self.cache.delete(self.cache.key("reseller", "dashboard", user_id))
        await self.cache.delete(
            self.cache.key("admin", "overview"),
            self.cache.key("admin", "revenue"),
        )
        if telegram_id is not None:
            await self.cache.delete(
                self.cache.key("user", telegram_id),
                self.cache.key("user", "telegram", telegram_id),
            )

    async def _safe_stars_cache_invalidation(
        self,
        user_id: int,
        telegram_id: int | None = None,
        *,
        products: bool = False,
    ) -> None:
        try:
            await self._invalidate_user_order_cache(user_id, telegram_id)
            if products:
                await self.products._invalidate_products()
        except Exception as exc:
            logger.warning(
                "STARS_CACHE_INVALIDATION_FAILED user_id=%s products=%s error=%s",
                user_id,
                products,
                type(exc).__name__,
            )

    @staticmethod
    async def _release_expired_stars_for_product(conn: Any, product_id: int) -> list[int]:
        rows = await conn.fetch(
            """
            SELECT id
            FROM orders
            WHERE product_id = $1
              AND payment_source = 'telegram_stars'
              AND status = 'awaiting_payment'
              AND (
                    stars_reserved_at < now() - interval '10 minutes'
                    OR (stars_reserved_at IS NULL AND created_at < now() - interval '15 minutes')
                  )
            FOR UPDATE
            """,
            product_id,
        )
        order_ids = [int(row["id"]) for row in rows]
        if not order_ids:
            return []
        await conn.execute(
            """
            UPDATE stock_items
            SET status = 'available', order_id = NULL
            WHERE order_id = ANY($1::bigint[]) AND status = 'reserved'
            """,
            order_ids,
        )
        await conn.execute(
            """
            UPDATE orders
            SET status = 'cancelled',
                rejected_reason = 'Telegram Stars invoice expired',
                updated_at = now()
            WHERE id = ANY($1::bigint[]) AND status = 'awaiting_payment'
            """,
            order_ids,
        )
        return order_ids

    async def cleanup_expired_stars_reservations(self) -> int:
        async with self.db.transaction() as conn:
            rows = await conn.fetch(
                """
                SELECT id
                FROM orders
                WHERE payment_source = 'telegram_stars'
                  AND status = 'awaiting_payment'
                  AND (
                        stars_reserved_at < now() - interval '10 minutes'
                        OR (stars_reserved_at IS NULL AND created_at < now() - interval '15 minutes')
                      )
                ORDER BY COALESCE(stars_reserved_at, created_at)
                LIMIT 500
                FOR UPDATE SKIP LOCKED
                """
            )
            order_ids = [int(row["id"]) for row in rows]
            if not order_ids:
                return 0
            await conn.execute(
                """
                UPDATE stock_items
                SET status = 'available', order_id = NULL
                WHERE order_id = ANY($1::bigint[]) AND status = 'reserved'
                """,
                order_ids,
            )
            await conn.execute(
                """
                UPDATE orders
                SET status = 'cancelled',
                    rejected_reason = 'Telegram Stars invoice expired',
                    updated_at = now()
                WHERE id = ANY($1::bigint[]) AND status = 'awaiting_payment'
                """,
                order_ids,
            )
        await self.products._invalidate_products()
        return len(order_ids)

    async def create_pending_stars_order(
        self,
        user_id: int,
        product_id: int,
        quantity: int,
        order_source: str = "normal",
        expected_subtotal: Decimal | None = None,
    ) -> dict[str, Any]:
        quantity = self._quantity(quantity)
        config = await self.stars.config()
        if not config["enabled"]:
            raise ValueError("STARS_DISABLED")
        payload = f"stars_{secrets.token_urlsafe(24)}"
        async with self.db.transaction() as conn:
            user = await conn.fetchrow("SELECT * FROM users WHERE id = $1 FOR UPDATE", user_id)
            if not user or user["is_banned"]:
                raise ValueError("Account unavailable")
            product = await conn.fetchrow(
                """
                SELECT p.*,
                       COALESCE((
                           SELECT cp.price
                           FROM custom_prices cp
                           WHERE cp.user_id = $2
                             AND cp.product_id = p.id
                             AND cp.is_active
                             AND (cp.expires_at IS NULL OR cp.expires_at > now())
                           LIMIT 1
                       ), p.price) AS effective_price
                FROM products p
                WHERE p.id = $1 AND p.is_active
                FOR UPDATE
                """,
                product_id,
                user_id,
            )
            if not product:
                raise ValueError("Product not found")
            if product.get("ranger_plan_id") is not None:
                raise ValueError("RANGER_BALANCE_CHECKOUT_ONLY")
            expired_order_ids = await self._release_expired_stars_for_product(conn, product_id)
            superseded = await conn.fetch(
                """
                SELECT id, stars_instruction_message_id, stars_cancel_message_id,
                       stars_invoice_message_id
                FROM orders
                WHERE user_id = $1
                  AND payment_source = 'telegram_stars'
                  AND status = 'awaiting_payment'
                  AND telegram_payment_charge_id IS NULL
                ORDER BY id
                FOR UPDATE
                """,
                user_id,
            )
            superseded_ids = [int(row["id"]) for row in superseded]
            if superseded_ids:
                await conn.execute(
                    """
                    UPDATE stock_items
                    SET status = 'available', order_id = NULL
                    WHERE order_id = ANY($1::bigint[]) AND status = 'reserved'
                    """,
                    superseded_ids,
                )
                await conn.execute(
                    """
                    UPDATE orders
                    SET status = 'cancelled',
                        rejected_reason = 'Superseded by a newer Telegram Stars invoice',
                        stars_reserved_at = NULL,
                        updated_at = now()
                    WHERE id = ANY($1::bigint[])
                      AND status = 'awaiting_payment'
                      AND telegram_payment_charge_id IS NULL
                    """,
                    superseded_ids,
                )
            stock_count = await conn.fetchval(
                "SELECT COUNT(*)::int FROM stock_items WHERE product_id = $1 AND status = 'available'",
                product_id,
            )
            if int(stock_count or 0) < quantity:
                raise ValueError("OUT_OF_STOCK")
            source = "reseller" if order_source == "reseller" else "normal"
            unit_price = (
                await self.resellers.validate_price(conn, user_id, product_id)
                if source == "reseller"
                else Decimal(product["effective_price"])
            )
            subtotal = (unit_price * quantity).quantize(Decimal("0.01"))
            if source == "reseller" and expected_subtotal is not None:
                expected = Decimal(str(expected_subtotal)).quantize(Decimal("0.01"))
                if subtotal != expected:
                    raise ValueError("RESELLER_PRICE_CHANGED")
            stars_amount = self.stars.calculate_amount(subtotal, config)
            order = await conn.fetchrow(
                """
                INSERT INTO orders (
                    user_id, product_id, amount, discount_amount, total_amount,
                    status, quantity, payment_source, payment_method, order_source,
                    reseller_user_id, stars_amount, stars_currency, stars_rate,
                    stars_rounding_mode, stars_invoice_payload
                )
                VALUES (
                    $1, $2, $3, 0, $3, 'awaiting_payment', $4,
                    'telegram_stars', 'Telegram Stars Pay', $5, $6,
                    $7, 'XTR', $8, $9, $10
                )
                RETURNING *
                """,
                user_id,
                product_id,
                subtotal,
                quantity,
                source,
                user_id if source == "reseller" else None,
                stars_amount,
                Decimal(str(config["per_usd"])),
                config["rounding_mode"],
                payload,
            )
        await self._safe_stars_cache_invalidation(
            user_id,
            user["telegram_id"],
            products=bool(expired_order_ids or superseded_ids),
        )
        return dict(order) | {
            "product_name": product["name"],
            "duration_days": product["duration_days"],
            "variant_name": product["variant_name"],
            "stars_instruction_text": config["instruction_text"],
            "superseded_messages": [
                {
                    "instruction": row["stars_instruction_message_id"],
                    "cancel": row["stars_cancel_message_id"],
                    "invoice": row["stars_invoice_message_id"],
                }
                for row in superseded
            ],
        }

    async def reserve_stars_order(
        self,
        payload: str,
        telegram_id: int,
        currency: str,
        total_amount: int,
    ) -> dict[str, Any]:
        if not await self.stars.enabled():
            raise ValueError("Telegram Stars Pay is currently disabled")
        async with self.db.transaction() as conn:
            identity = await conn.fetchrow(
                "SELECT user_id, product_id FROM orders WHERE stars_invoice_payload = $1",
                payload,
            )
            if not identity:
                raise ValueError("Invalid Stars invoice")
            await conn.fetchrow("SELECT id FROM users WHERE id = $1 FOR UPDATE", identity["user_id"])
            await conn.fetchrow("SELECT id FROM products WHERE id = $1 FOR UPDATE", identity["product_id"])
            order = await conn.fetchrow(
                """
                SELECT o.*, u.telegram_id, u.is_banned, p.is_active AS product_active
                FROM orders o
                JOIN users u ON u.id = o.user_id
                JOIN products p ON p.id = o.product_id
                WHERE o.stars_invoice_payload = $1
                FOR UPDATE OF o
                """,
                payload,
            )
            if not order or int(order["telegram_id"]) != int(telegram_id):
                raise ValueError("Invalid Stars invoice")
            if order["is_banned"] or not order["product_active"]:
                raise ValueError("Product or account unavailable")
            if order["payment_source"] != "telegram_stars" or order["status"] != "awaiting_payment":
                raise ValueError("Stars invoice is no longer payable")
            if currency != "XTR" or int(total_amount) != int(order["stars_amount"] or 0):
                raise ValueError("Stars invoice amount mismatch")
            reserved = await conn.fetch(
                """
                SELECT id
                FROM stock_items
                WHERE order_id = $1 AND status = 'reserved'
                ORDER BY id
                FOR UPDATE
                """,
                order["id"],
            )
            needed = int(order["quantity"] or 1) - len(reserved)
            if needed > 0:
                available = await conn.fetch(
                    """
                    SELECT id
                    FROM stock_items
                    WHERE product_id = $1 AND status = 'available'
                    ORDER BY id
                    LIMIT $2
                    FOR UPDATE SKIP LOCKED
                    """,
                    order["product_id"],
                    needed,
                )
                if len(available) < needed:
                    raise ValueError("OUT_OF_STOCK")
                ids = [int(row["id"]) for row in available]
                await conn.execute(
                    """
                    UPDATE stock_items
                    SET status = 'reserved', order_id = $1
                    WHERE id = ANY($2::bigint[])
                    """,
                    order["id"],
                    ids,
                )
            updated = await conn.fetchrow(
                """
                UPDATE orders
                SET stars_reserved_at = now(), updated_at = now()
                WHERE id = $1
                RETURNING *
                """,
                order["id"],
            )
        await self._safe_stars_cache_invalidation(
            int(updated["user_id"]),
            int(order["telegram_id"]),
            products=True,
        )
        return dict(updated)

    async def complete_stars_order(
        self,
        *,
        payload: str,
        telegram_id: int,
        currency: str,
        total_amount: int,
        telegram_charge_id: str,
        provider_charge_id: str | None,
    ) -> dict[str, Any]:
        try:
            async with self.db.transaction() as conn:
                identity = await conn.fetchrow(
                    "SELECT user_id, product_id FROM orders WHERE stars_invoice_payload = $1",
                    payload,
                )
                if not identity:
                    raise ValueError("Invalid Stars payment payload")
                await conn.fetchrow("SELECT id FROM users WHERE id = $1 FOR UPDATE", identity["user_id"])
                await conn.fetchrow("SELECT id FROM products WHERE id = $1 FOR UPDATE", identity["product_id"])
                order = await conn.fetchrow(
                    """
                    SELECT o.*, p.name AS product_name, p.duration_days, p.variant_name,
                           p.is_active AS product_active, u.telegram_id, u.username, u.balance
                    FROM orders o
                    JOIN products p ON p.id = o.product_id
                    JOIN users u ON u.id = o.user_id
                    WHERE o.stars_invoice_payload = $1
                    FOR UPDATE OF o
                    """,
                    payload,
                )
                if not order or int(order["telegram_id"]) != int(telegram_id):
                    raise ValueError("Invalid Stars payment payload")
                if order["telegram_payment_charge_id"]:
                    if (
                        order["telegram_payment_charge_id"] == telegram_charge_id
                        and order["status"] in {"completed", "refunded"}
                    ):
                        return dict(order) | {"already_processed": True}
                    raise ValueError("Stars order already processed")
                if order["payment_source"] != "telegram_stars" or order["status"] != "awaiting_payment":
                    raise ValueError("Stars order is no longer payable")
                if currency != "XTR" or int(total_amount) != int(order["stars_amount"] or 0):
                    raise ValueError("Stars payment amount mismatch")
                duplicate_charge = await conn.fetchval(
                    "SELECT id FROM orders WHERE telegram_payment_charge_id = $1 AND id <> $2",
                    telegram_charge_id,
                    order["id"],
                )
                if duplicate_charge:
                    raise ValueError("Duplicate Telegram Stars charge")
                stock_rows = await conn.fetch(
                    """
                    SELECT id, payload
                    FROM stock_items
                    WHERE order_id = $1 AND status = 'reserved'
                    ORDER BY id
                    FOR UPDATE
                    """,
                    order["id"],
                )
                needed = int(order["quantity"] or 1) - len(stock_rows)
                if needed > 0:
                    available = await conn.fetch(
                        """
                        SELECT id, payload
                        FROM stock_items
                        WHERE product_id = $1 AND status = 'available'
                        ORDER BY id
                        LIMIT $2
                        FOR UPDATE SKIP LOCKED
                        """,
                        order["product_id"],
                        needed,
                    )
                    stock_rows.extend(available)
                if len(stock_rows) < int(order["quantity"] or 1):
                    await conn.execute(
                        """
                        UPDATE stock_items
                        SET status = 'available', order_id = NULL
                        WHERE order_id = $1 AND status = 'reserved'
                        """,
                        order["id"],
                    )
                    review = await conn.fetchrow(
                        """
                        UPDATE orders
                        SET status = 'waiting_review',
                            telegram_payment_charge_id = $2,
                            provider_payment_charge_id = NULLIF($3, ''),
                            stars_paid_at = now(),
                            stars_reserved_at = NULL,
                            rejected_reason = 'Stars paid but stock delivery was unavailable',
                            updated_at = now()
                        WHERE id = $1
                        RETURNING *
                        """,
                        order["id"],
                        telegram_charge_id,
                        provider_charge_id or "",
                    )
                    await self._safe_stars_cache_invalidation(
                        int(order["user_id"]),
                        int(order["telegram_id"]),
                        products=True,
                    )
                    return dict(review) | {
                        "requires_refund": True,
                        "telegram_id": order["telegram_id"],
                        "product_name": order["product_name"],
                    }
                stock_rows = stock_rows[: int(order["quantity"] or 1)]
                stock_ids = [int(row["id"]) for row in stock_rows]
                delivered_payload = "\n\n---\n\n".join(str(row["payload"]) for row in stock_rows)
                await conn.execute(
                    """
                    UPDATE stock_items
                    SET status = 'sold', order_id = $1, sold_at = now()
                    WHERE id = ANY($2::bigint[])
                    """,
                    order["id"],
                    stock_ids,
                )
                completed = await conn.fetchrow(
                    """
                    UPDATE orders
                    SET status = 'completed',
                        stock_item_id = $2,
                        delivered_payload = $3,
                        telegram_payment_charge_id = $4,
                        provider_payment_charge_id = NULLIF($5, ''),
                        stars_paid_at = now(),
                        completed_at = now(),
                        updated_at = now()
                    WHERE id = $1
                    RETURNING *
                    """,
                    order["id"],
                    stock_ids[0],
                    delivered_payload,
                    telegram_charge_id,
                    provider_charge_id or "",
                )
                await conn.execute(
                    """
                    INSERT INTO transactions (
                        user_id, type, amount, balance_before, balance_after,
                        reference_type, reference_id, description
                    )
                    VALUES ($1, 'purchase', $2, $3, $3, 'order', $4, $5)
                    """,
                    order["user_id"],
                    -order["total_amount"],
                    order["balance"],
                    order["id"],
                    f"Telegram Stars purchase: {order['product_name']} ({total_amount} XTR)",
                )
                referral_reward = await self.referrals.reward_referrer_once(
                    conn,
                    order["user_id"],
                    "order",
                    order["id"],
                )
                stock_out_notification = await self.products.claim_stock_out_notification(
                    conn,
                    order["product_id"],
                    order["id"],
                )
        except asyncpg.exceptions.UniqueViolationError as exc:
            if "idx_orders_telegram_payment_charge_id" in str(exc):
                raise ValueError("Duplicate Telegram Stars charge") from None
            raise
        await self._safe_stars_cache_invalidation(
            int(order["user_id"]),
            int(order["telegram_id"]),
            products=True,
        )
        if referral_reward:
            try:
                await self.cache.delete(
                    self.cache.key("user", referral_reward["telegram_id"]),
                    self.cache.key("user", "telegram", referral_reward["telegram_id"]),
                )
            except Exception as exc:
                logger.warning(
                    "STARS_REFERRAL_CACHE_INVALIDATION_FAILED order_id=%s error=%s",
                    order["id"],
                    type(exc).__name__,
                )
        return dict(completed) | {
            "product_name": order["product_name"],
            "duration_days": order["duration_days"],
            "variant_name": order["variant_name"],
            "delivered_payload": delivered_payload,
            "referral_reward": referral_reward,
            "stock_out_event": (
                stock_out_notification
                | {
                    "product_name": order["product_name"],
                    "duration_days": order["duration_days"],
                    "variant_name": order["variant_name"],
                    "buyer_telegram_id": order["telegram_id"],
                    "buyer_username": order["username"],
                }
                if stock_out_notification
                else None
            ),
        }

    async def save_stars_message_ids(
        self,
        order_id: int,
        user_id: int,
        *,
        instruction_message_id: int | None,
        invoice_message_id: int | None,
        cancel_message_id: int | None,
    ) -> None:
        await self.db.execute(
            """
            UPDATE orders
            SET stars_instruction_message_id = $3,
                stars_invoice_message_id = $4,
                stars_cancel_message_id = $5,
                updated_at = now()
            WHERE id = $1
              AND user_id = $2
              AND payment_source = 'telegram_stars'
              AND status = 'awaiting_payment'
              AND telegram_payment_charge_id IS NULL
            """,
            order_id,
            user_id,
            instruction_message_id,
            invoice_message_id,
            cancel_message_id,
        )

    async def cancel_pending_stars_order(
        self,
        order_id: int,
        user_id: int,
        reason: str = "Telegram Stars payment cancelled by user",
    ) -> dict[str, Any]:
        async with self.db.transaction() as conn:
            order = await conn.fetchrow(
                """
                SELECT o.*, p.name AS product_name, p.duration_days, p.variant_name
                FROM orders o
                JOIN products p ON p.id = o.product_id
                WHERE o.id = $1
                  AND o.user_id = $2
                  AND o.payment_source = 'telegram_stars'
                FOR UPDATE OF o
                """,
                order_id,
                user_id,
            )
            if not order:
                raise ValueError("Stars payment request not found")
            if order["telegram_payment_charge_id"] or order["status"] in {"completed", "refunded"}:
                return dict(order) | {"cancelled": False, "already_paid": True}
            if order["status"] != "awaiting_payment":
                return dict(order) | {"cancelled": False, "already_paid": False}
            await conn.execute(
                """
                UPDATE stock_items
                SET status = 'available', order_id = NULL
                WHERE order_id = $1 AND status = 'reserved'
                """,
                order_id,
            )
            updated = await conn.fetchrow(
                """
                UPDATE orders
                SET status = 'cancelled',
                    rejected_reason = $2,
                    stars_reserved_at = NULL,
                    updated_at = now()
                WHERE id = $1
                RETURNING *
                """,
                order_id,
                reason,
            )
        await self._safe_stars_cache_invalidation(user_id, products=True)
        return dict(updated) | {
            "cancelled": True,
            "already_paid": False,
            "product_name": order["product_name"],
            "duration_days": order["duration_days"],
            "variant_name": order["variant_name"],
        }

    async def expire_stars_order(self, order_id: int) -> bool:
        async with self.db.transaction() as conn:
            order = await conn.fetchrow(
                """
                SELECT id, user_id, product_id, status, stars_reserved_at, created_at
                FROM orders
                WHERE id = $1 AND payment_source = 'telegram_stars'
                FOR UPDATE
                """,
                order_id,
            )
            if (
                not order
                or order["status"] != "awaiting_payment"
            ):
                return False
            expired = await conn.fetchval(
                """
                SELECT CASE
                    WHEN $1::timestamptz IS NULL
                        THEN $2::timestamptz < now() - interval '15 minutes'
                    ELSE $1::timestamptz < now() - interval '10 minutes'
                END
                """,
                order["stars_reserved_at"],
                order["created_at"],
            )
            if not expired:
                return False
            await conn.execute(
                """
                UPDATE stock_items
                SET status = 'available', order_id = NULL
                WHERE order_id = $1 AND status = 'reserved'
                """,
                order_id,
            )
            await conn.execute(
                """
                UPDATE orders
                SET status = 'cancelled',
                    rejected_reason = 'Telegram Stars invoice expired',
                    updated_at = now()
                WHERE id = $1
                """,
                order_id,
            )
        await self._safe_stars_cache_invalidation(int(order["user_id"]), products=True)
        return True

    async def mark_stars_refunded(self, order_id: int, telegram_charge_id: str) -> dict[str, Any]:
        row = await self.db.fetchrow(
            """
            UPDATE orders
            SET status = 'refunded', stars_refunded_at = now(), updated_at = now()
            WHERE id = $1
              AND telegram_payment_charge_id = $2
              AND payment_source = 'telegram_stars'
              AND status IN ('waiting_review', 'completed')
            RETURNING *
            """,
            order_id,
            telegram_charge_id,
        )
        if not row:
            raise ValueError("Stars refund state unavailable")
        await self._safe_stars_cache_invalidation(int(row["user_id"]), products=True)
        return dict(row)

    async def record_rejected_stars_payment_refund(
        self,
        *,
        payload: str,
        telegram_id: int,
        telegram_charge_id: str,
        provider_charge_id: str | None,
    ) -> dict[str, Any] | None:
        try:
            async with self.db.transaction() as conn:
                order = await conn.fetchrow(
                    """
                    SELECT o.id, o.user_id, o.status, o.telegram_payment_charge_id, u.telegram_id
                    FROM orders o
                    JOIN users u ON u.id = o.user_id
                    WHERE o.stars_invoice_payload = $1
                      AND o.payment_source = 'telegram_stars'
                    FOR UPDATE OF o
                    """,
                    payload,
                )
                if not order or int(order["telegram_id"]) != int(telegram_id):
                    return None
                if order["status"] in {"completed", "refunded"}:
                    return dict(order)
                await conn.execute(
                    """
                    UPDATE stock_items
                    SET status = 'available', order_id = NULL
                    WHERE order_id = $1 AND status = 'reserved'
                    """,
                    order["id"],
                )
                updated = await conn.fetchrow(
                    """
                    UPDATE orders
                    SET status = 'refunded',
                        telegram_payment_charge_id = COALESCE(telegram_payment_charge_id, $2),
                        provider_payment_charge_id = COALESCE(
                            provider_payment_charge_id,
                            NULLIF($3, '')
                        ),
                        stars_paid_at = COALESCE(stars_paid_at, now()),
                        stars_refunded_at = now(),
                        stars_reserved_at = NULL,
                        updated_at = now()
                    WHERE id = $1
                    RETURNING *
                    """,
                    order["id"],
                    telegram_charge_id,
                    provider_charge_id or "",
                )
        except asyncpg.exceptions.UniqueViolationError:
            logger.warning(
                "STARS_REJECTED_REFUND_CHARGE_CONFLICT user_id=%s payload=%s",
                telegram_id,
                payload[:24],
            )
            return None
        await self._safe_stars_cache_invalidation(int(updated["user_id"]), products=True)
        return dict(updated)

    async def stars_refund_target(self, order_id: int) -> dict[str, Any]:
        row = await self.db.fetchrow(
            """
            SELECT o.id, o.status, o.payment_source, o.telegram_payment_charge_id,
                   o.stars_amount, u.telegram_id
            FROM orders o
            JOIN users u ON u.id = o.user_id
            WHERE o.id = $1
            """,
            order_id,
        )
        if not row:
            raise ValueError("Order not found")
        if row["payment_source"] != "telegram_stars":
            raise ValueError("Order is not a Telegram Stars payment")
        if row["status"] != "completed" or not row["telegram_payment_charge_id"]:
            raise ValueError("Only completed Telegram Stars orders can be refunded")
        return dict(row)

    async def _fulfill_ranger_order(
        self, order_id: int, plan_id: int, quantity: int, idempotency_key: str, *, retry: bool = False
    ) -> dict[str, Any]:
        """Send (or safely re-send) one supplier purchase.

        On a retry we never auto-refund: a rejection of the second request does not prove
        that the first one was not charged.
        """
        try:
            result = await self.ranger.generate(plan_id, quantity, idempotency_key)
            data = result.get("data") if isinstance(result.get("data"), dict) else result
            allocated = int(data.get("allocated_quantity") or 0)
            raw_keys = data.get("keys") or []
            keys = []
            for item in raw_keys:
                if isinstance(item, dict):
                    item = item.get("key") or item.get("license_key")
                if item:
                    keys.append(str(item))
            remote_id = str(data.get("order_id") or "") or None
            total_cost = data.get("total_cost")
            total_cost = Decimal(str(total_cost)) if total_cost is not None else None
            payload = "\n\n---\n\n".join(keys[:quantity]) or None
            if allocated != quantity or len(keys) < quantity:
                # Keep any keys received so the admin can deliver them; the customer cannot see pending orders.
                await self.db.execute(
                    """UPDATE orders SET ranger_order_id=COALESCE($2, ranger_order_id), ranger_status='partial',
                       ranger_allocated_quantity=$3, ranger_total_cost=$4,
                       delivered_payload=COALESCE($5, delivered_payload), updated_at=now()
                       WHERE id=$1 AND status='pending'""",
                    order_id, remote_id, allocated, total_cost, payload,
                )
                return {"ranger_pending": True, "ranger_partial": True}
            row = await self.db.fetchrow(
                """UPDATE orders SET delivered_payload=$2, ranger_order_id=$3,
                   ranger_status='completed', ranger_allocated_quantity=$4,
                   ranger_total_cost=$5, status='completed', completed_at=now(), updated_at=now()
                   WHERE id=$1 AND status='pending' RETURNING *""",
                order_id, payload, remote_id, allocated, total_cost,
            )
            return {"ranger_completed": True, "order": dict(row)} if row else {}
        except RangerError as exc:
            if not exc.uncertain and not retry:
                await self._refund_pending_supplier_order(order_id, str(exc), None)
                logger.warning("RANGER_ORDER_REFUNDED order_id=%s reason=%s", order_id, str(exc))
                return {"ranger_refunded": True}
            logger.warning("RANGER_ORDER_UNCERTAIN order_id=%s reason=%s", order_id, str(exc))
        except Exception as exc:
            logger.error("RANGER_ORDER_UNCERTAIN order_id=%s error=%s", order_id, type(exc).__name__)
        await self.db.execute(
            "UPDATE orders SET ranger_status='uncertain', updated_at=now() WHERE id=$1 AND status='pending'",
            order_id,
        )
        return {"ranger_pending": True, "ranger_uncertain": True}

    async def _refund_pending_supplier_order(self, order_id: int, reason: str, admin_id: int | None) -> dict[str, Any]:
        async with self.db.transaction() as conn:
            order = await conn.fetchrow("SELECT * FROM orders WHERE id=$1 FOR UPDATE", order_id)
            if not order or order["status"] != "pending" or not order["ranger_idempotency_key"]:
                raise ValueError("This supplier order is no longer pending")
            user = await conn.fetchrow("SELECT * FROM users WHERE id=$1 FOR UPDATE", order["user_id"])
            before = user["balance"]
            after = before + order["total_amount"]
            await conn.execute("UPDATE users SET balance=$1, updated_at=now() WHERE id=$2", after, user["id"])
            await conn.execute(
                "UPDATE orders SET status='refunded', ranger_status='failed', refund_reason=$2, refunded_at=now(), updated_at=now() WHERE id=$1",
                order_id, reason,
            )
            if order["coupon_id"]:
                await conn.execute("DELETE FROM coupon_redemptions WHERE order_id=$1", order_id)
                await conn.execute("UPDATE coupons SET used_count=GREATEST(0, used_count-1) WHERE id=$1", order["coupon_id"])
            await conn.execute(
                """INSERT INTO transactions (user_id, type, amount, balance_before, balance_after,
                   reference_type, reference_id, description, created_by_admin_id)
                   VALUES ($1, 'refund', $2, $3, $4, 'order', $5, $6, $7)""",
                user["id"], order["total_amount"], before, after, order_id,
                "Ranger fulfillment failed; balance returned", admin_id,
            )
        await self._invalidate_user_order_cache(user["id"], user["telegram_id"])
        return dict(order)

    async def pending_supplier_orders(self) -> list[dict[str, Any]]:
        rows = await self.db.fetch(
            """SELECT o.*, p.name AS product_name, p.variant_name, p.duration_days, u.telegram_id, u.username
               FROM orders o JOIN products p ON p.id=o.product_id JOIN users u ON u.id=o.user_id
               WHERE o.ranger_idempotency_key IS NOT NULL AND o.status='pending'
               ORDER BY o.created_at"""
        )
        return rows_to_dicts(rows)

    async def _supplier_order_completed(self, order_id: int) -> dict[str, Any]:
        """Post-completion work for orders finished by the admin; returns data for the customer message."""
        row = await self.db.fetchrow(
            """SELECT o.*, p.name AS product_name, p.variant_name, p.duration_days, u.telegram_id, u.balance
               FROM orders o JOIN products p ON p.id=o.product_id JOIN users u ON u.id=o.user_id WHERE o.id=$1""",
            order_id,
        )
        async with self.db.transaction() as conn:
            await self.referrals.reward_referrer_once(conn, row["user_id"], "order", order_id)
        await self._invalidate_user_order_cache(row["user_id"], row["telegram_id"])
        return dict(row)

    async def retry_supplier_order(self, order_id: int) -> dict[str, Any] | None:
        """Re-send with the SAME idempotency key. Returns the order if it completed now."""
        order = await self.db.fetchrow("SELECT * FROM orders WHERE id=$1", order_id)
        if not order or order["status"] != "pending" or not order["ranger_idempotency_key"]:
            raise ValueError("This supplier order is no longer pending")
        if not order["ranger_plan_id"]:
            raise ValueError("Original Plan ID is unknown; check supplier history and resolve manually")
        result = await self._fulfill_ranger_order(
            order_id, int(order["ranger_plan_id"]), int(order["quantity"] or 1),
            order["ranger_idempotency_key"], retry=True,
        )
        return await self._supplier_order_completed(order_id) if result.get("ranger_completed") else None

    async def deliver_supplier_order(self, order_id: int, delivery_text: str) -> dict[str, Any]:
        if not delivery_text.strip():
            raise ValueError("Enter the keys to deliver")
        row = await self.db.fetchrow(
            """UPDATE orders SET delivered_payload=$2, status='completed', ranger_status='manual',
               completed_at=now(), updated_at=now()
               WHERE id=$1 AND status='pending' AND ranger_idempotency_key IS NOT NULL RETURNING id""",
            order_id, delivery_text.strip(),
        )
        if not row:
            raise ValueError("This supplier order is no longer pending")
        return await self._supplier_order_completed(order_id)

    async def refund_supplier_order(self, order_id: int) -> None:
        await self._refund_pending_supplier_order(order_id, "Refunded by admin (supplier order)", 0)

    async def buy_product(
        self,
        user_id: int,
        product_id: int,
        quantity: int = 1,
        coupon_code: str | None = None,
        order_source: str = "normal",
        expected_subtotal: Decimal | None = None,
    ) -> dict[str, Any]:
        quantity = self._quantity(quantity)
        mapping = await self.db.fetchrow(
            "SELECT ranger_plan_id, ranger_product_id FROM products WHERE id=$1 AND is_active", product_id
        )
        ranger_plan_id = mapping["ranger_plan_id"] if mapping else None
        ranger_product_id = mapping["ranger_product_id"] if mapping else None
        if ranger_plan_id is not None:
            try:
                live_plan = await self.ranger.get_plan(int(ranger_plan_id))
            except RangerError as exc:
                logger.warning("RANGER_PRECHECK_FAILED product_id=%s reason=%s", product_id, str(exc))
                raise ValueError("This product is temporarily unavailable. You were not charged.") from None
            live_supplier = live_plan.get("product_id")
            if ranger_product_id and live_supplier is not None and int(live_supplier) != int(ranger_product_id):
                logger.warning("RANGER_MAPPING_STALE product_id=%s plan_id=%s", product_id, ranger_plan_id)
                raise ValueError("This product is temporarily unavailable. You were not charged.")
            if live_plan.get("maintenance"):
                raise ValueError("This product is under maintenance. You were not charged.")
            live_price = live_plan.get("your_price")
            if live_price is None:
                live_price = live_plan.get("price")
            live_stock = live_plan.get("stock")
            if live_stock is not None and int(live_stock) < quantity:
                raise ValueError("Not enough stock available. You were not charged.")
            if live_price is None:
                raise ValueError("This product is temporarily unavailable. You were not charged.")
            try:
                ranger_quoted_cost = (Decimal(str(live_price)) * quantity).quantize(Decimal("0.01"))
            except Exception:
                raise ValueError("This product is temporarily unavailable. You were not charged.") from None
        else:
            ranger_quoted_cost = None
        async with self.db.transaction() as conn:
            user = await conn.fetchrow("SELECT * FROM users WHERE id = $1 FOR UPDATE", user_id)
            if not user or user["is_banned"]:
                raise ValueError("Account unavailable")
            product = await conn.fetchrow(
                """
                SELECT p.*,
                       COALESCE(
                           (
                               SELECT cp.price
                               FROM custom_prices cp
                               WHERE cp.user_id = $2
                                 AND cp.product_id = p.id
                                 AND cp.is_active
                                 AND (cp.expires_at IS NULL OR cp.expires_at > now())
                               LIMIT 1
                           ),
                           p.price
                       ) AS effective_price
                FROM products p
                WHERE p.id = $1 AND p.is_active
                FOR UPDATE
                """,
                product_id,
                user_id,
            )
            if not product:
                raise ValueError("Product not found")
            # The user row is locked above, so two taps cannot both pass this check.
            if ranger_plan_id is not None and await conn.fetchval(
                """SELECT 1 FROM orders WHERE user_id=$1 AND product_id=$2 AND status='pending'
                   AND ranger_idempotency_key IS NOT NULL LIMIT 1""",
                user_id, product_id,
            ):
                raise ValueError("Your previous order for this package is still processing. Please contact support.")
            stock_rows = []
            if ranger_plan_id is None:
                stock_rows = await conn.fetch(
                    """
                    SELECT * FROM stock_items
                    WHERE product_id = $1 AND status = 'available'
                    ORDER BY id LIMIT $2 FOR UPDATE SKIP LOCKED
                    """, product_id, quantity,
                )
                if len(stock_rows) < quantity:
                    raise ValueError("OUT_OF_STOCK")
            source = "reseller" if order_source == "reseller" else "normal"
            unit_price = (
                await self.resellers.validate_price(conn, user_id, product_id)
                if source == "reseller"
                else Decimal(product["effective_price"])
            )
            subtotal = (unit_price * quantity).quantize(Decimal("0.01"))
            if source == "reseller" and expected_subtotal is not None:
                expected = Decimal(str(expected_subtotal)).quantize(Decimal("0.01"))
                if subtotal != expected:
                    raise ValueError("RESELLER_PRICE_CHANGED")
            coupon, discount = await self.coupons.validate_for_order(conn, user_id, coupon_code, subtotal)
            total = (subtotal - discount).quantize(Decimal("0.01"))
            if user["balance"] < total:
                raise ValueError(f"Insufficient balance. Need {total} {self.settings.currency}")
            before = user["balance"]
            after = before - total
            stock_ids = [row["id"] for row in stock_rows]
            delivered_payload = "\n\n---\n\n".join(str(row["payload"]) for row in stock_rows) if stock_rows else None
            ranger_idempotency_key = secrets.token_urlsafe(32) if ranger_plan_id is not None else None
            await conn.execute("UPDATE users SET balance = $1, updated_at = now() WHERE id = $2", after, user_id)
            order = await conn.fetchrow(
                """
                INSERT INTO orders (
                    user_id, product_id, stock_item_id, amount, discount_amount, total_amount,
                    status, delivered_payload, coupon_id, completed_at, quantity,
                    payment_source, payment_method, order_source, reseller_user_id,
                    ranger_idempotency_key, ranger_status, ranger_quoted_cost,
                    ranger_plan_id, ranger_product_id
                )
                VALUES (
                    $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11,
                    'balance', 'Account Balance', $12, $13, $14, $15, $16, $17, $18
                ) RETURNING *
                """,
                user_id, product_id, stock_ids[0] if stock_ids else None, subtotal, discount, total,
                "pending" if ranger_plan_id is not None else "completed", delivered_payload,
                coupon["id"] if coupon else None, None if ranger_plan_id is not None else __import__('datetime').datetime.now(__import__('datetime').timezone.utc),
                quantity, source, user_id if source == "reseller" else None,
                ranger_idempotency_key, "pending" if ranger_plan_id is not None else None,
                ranger_quoted_cost, ranger_plan_id, ranger_product_id if ranger_plan_id is not None else None,
            )
            if stock_ids:
                await conn.execute(
                    "UPDATE stock_items SET status='sold', order_id=$1, sold_at=now() WHERE id=ANY($2::bigint[])",
                    order["id"], stock_ids,
                )
            stock_out_notification = None if ranger_plan_id is not None else await self.products.claim_stock_out_notification(
                conn, product_id, order["id"],
            )
            await conn.execute(
                """
                INSERT INTO transactions (
                    user_id, type, amount, balance_before, balance_after,
                    reference_type, reference_id, description
                )
                VALUES ($1, 'purchase', $2, $3, $4, 'order', $5, $6)
                """,
                user_id,
                -total,
                before,
                after,
                order["id"],
                f"Purchase: {product['name']} x{quantity}",
            )
            if coupon:
                await conn.execute("UPDATE coupons SET used_count = used_count + 1 WHERE id = $1", coupon["id"])
                await conn.execute(
                    """
                    INSERT INTO coupon_redemptions (user_id, coupon_id, order_id, discount_amount)
                    VALUES ($1, $2, $3, $4)
                    """,
                    user_id,
                    coupon["id"],
                    order["id"],
                    discount,
                )
            referral_reward = None if ranger_plan_id is not None else await self.referrals.reward_referrer_once(conn, user_id, "order", order["id"])
        ranger_result = None
        if ranger_plan_id is not None:
            ranger_result = await self._fulfill_ranger_order(int(order["id"]), int(ranger_plan_id), quantity, ranger_idempotency_key)
            order = await self.db.fetchrow("SELECT * FROM orders WHERE id=$1", order["id"])
            if order and order["status"] == "completed":
                async with self.db.transaction() as conn:
                    referral_reward = await self.referrals.reward_referrer_once(conn, user_id, "order", order["id"])
        await self._invalidate_user_order_cache(user_id, user["telegram_id"])
        await self.cache.delete(self.cache.key("categories"))
        await self.cache.delete_pattern(self.cache.key("products", "*"))
        await self.resellers.invalidate_products()
        if referral_reward:
            await self.cache.delete(
                self.cache.key("user", referral_reward["telegram_id"]),
                self.cache.key("user", "telegram", referral_reward["telegram_id"]),
            )
        return dict(order) | {
            "product_name": product["name"],
            "duration_days": product["duration_days"],
            "variant_name": product["variant_name"],
            "new_balance": after,
            "referral_reward": referral_reward,
            **(ranger_result or {}),
            "stock_out_event": (
                stock_out_notification
                | {
                    "product_name": product["name"],
                    "duration_days": product["duration_days"],
                    "variant_name": product["variant_name"],
                    "buyer_telegram_id": user["telegram_id"],
                    "buyer_username": user["username"],
                }
                if stock_out_notification
                else None
            ),
        }

    async def pending_direct_order_count(self, user_id: int) -> int:
        value = await self.db.fetchval(
            """
            SELECT COUNT(*)::int
            FROM orders
            WHERE user_id = $1
              AND payment_source = 'direct'
              AND status IN ('pending', 'unpaid', 'awaiting_payment')
            """,
            user_id,
        )
        return int(value or 0)

    async def create_pending_direct_order(
        self,
        user_id: int,
        product_id: int,
        quantity: int,
        payment_method_name: str,
        order_source: str = "normal",
    ) -> dict[str, Any]:
        quantity = self._quantity(quantity)
        async with self.db.transaction() as conn:
            user = await conn.fetchrow("SELECT * FROM users WHERE id = $1 FOR UPDATE", user_id)
            if not user or user["is_banned"]:
                raise ValueError("Account unavailable")
            pending_count = await conn.fetchval(
                """
                SELECT COUNT(*)::int
                FROM orders
                WHERE user_id = $1
                  AND payment_source = 'direct'
                  AND status IN ('pending', 'unpaid', 'awaiting_payment')
                """,
                user_id,
            )
            if int(pending_count or 0) >= 2:
                raise ValueError("PENDING_ORDER_LIMIT")
            product = await conn.fetchrow(
                """
                SELECT p.*,
                       COALESCE(
                           (
                               SELECT cp.price
                               FROM custom_prices cp
                               WHERE cp.user_id = $2
                                 AND cp.product_id = p.id
                                 AND cp.is_active
                                 AND (cp.expires_at IS NULL OR cp.expires_at > now())
                               LIMIT 1
                           ),
                           p.price
                       ) AS effective_price
                FROM products p
                WHERE p.id = $1 AND p.is_active
                FOR UPDATE
                """,
                product_id,
                user_id,
            )
            if not product:
                raise ValueError("Product not found")
            if product.get("ranger_plan_id") is not None:
                raise ValueError("RANGER_BALANCE_CHECKOUT_ONLY")
            stock_count = await conn.fetchval(
                "SELECT COUNT(*) FROM stock_items WHERE product_id = $1 AND status = 'available'",
                product_id,
            )
            if int(stock_count or 0) < quantity:
                raise ValueError("OUT_OF_STOCK")
            source = "reseller" if order_source == "reseller" else "normal"
            unit_price = (
                await self.resellers.validate_price(conn, user_id, product_id)
                if source == "reseller"
                else Decimal(product["effective_price"])
            )
            subtotal = (unit_price * quantity).quantize(Decimal("0.01"))
            order = await conn.fetchrow(
                """
                INSERT INTO orders (
                    user_id, product_id, amount, discount_amount, total_amount,
                    status, quantity, payment_source, payment_method, order_source, reseller_user_id
                )
                VALUES ($1, $2, $3, 0, $3, 'awaiting_payment', $4, 'direct', $5, $6, $7)
                RETURNING *
                """,
                user_id,
                product_id,
                subtotal,
                quantity,
                payment_method_name,
                source,
                user_id if source == "reseller" else None,
            )
        await self._invalidate_user_order_cache(user_id, user["telegram_id"])
        return dict(order) | {
            "product_name": product["name"],
            "duration_days": product["duration_days"],
            "variant_name": product["variant_name"],
        }

    async def history(self, user_id: int, limit: int = 10) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 200))
        cache_key = self.cache.key("orders", "history", user_id, "completed", limit)
        cached = await self.cache.get_json(cache_key)
        if cached is not None:
            return cached
        rows = await self.db.fetch(
            """
            SELECT o.*, p.name AS product_name, p.duration_days
            FROM orders o
            JOIN products p ON p.id = o.product_id
            WHERE o.user_id = $1
              AND o.deleted_at IS NULL
              AND o.status IN ('completed', 'paid', 'approved')
            ORDER BY o.created_at DESC
            LIMIT $2
            """,
            user_id,
            limit,
        )
        orders = rows_to_dicts(rows)
        await self.cache.set_json(cache_key, orders, ttl=10)
        return orders

    async def list_admin(self, status: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        rows = await self.db.fetch(
            """
            WITH admin_orders AS (
                SELECT o.*,
                       (
                           o.status IN ('waiting_review', 'approved', 'completed', 'refunded', 'paid')
                           OR o.ranger_idempotency_key IS NOT NULL
                           OR (
                               o.payment_source = 'telegram_stars'
                               AND (
                                   o.telegram_payment_charge_id IS NOT NULL
                                   OR o.stars_paid_at IS NOT NULL
                               )
                           )
                           OR EXISTS (
                               SELECT 1
                               FROM topups t
                               WHERE t.order_id = o.id
                                 AND t.purpose = 'order'
                                 AND t.deleted_at IS NULL
                                 AND (
                                     NULLIF(btrim(t.transaction_id), '') IS NOT NULL
                                     OR NULLIF(btrim(t.screenshot_file_id), '') IS NOT NULL
                                 )
                           )
                       ) AS has_payment_evidence
                FROM orders o
                WHERE o.deleted_at IS NULL
            )
            SELECT o.*, p.name AS product_name, p.duration_days, p.variant_name,
                   u.telegram_id, u.username
            FROM admin_orders o
            JOIN products p ON p.id = o.product_id
            JOIN users u ON u.id = o.user_id
            WHERE CASE
                WHEN $1::text = 'unsubmitted' THEN NOT o.has_payment_evidence
                ELSE o.has_payment_evidence AND ($1::text IS NULL OR o.status = $1)
            END
            ORDER BY o.created_at DESC
            LIMIT $2
            """,
            status,
            limit,
        )
        return rows_to_dicts(rows)

    async def refund(self, order_id: int, admin_id: int | None, reason: str) -> dict[str, Any]:
        async with self.db.transaction() as conn:
            order = await conn.fetchrow("SELECT * FROM orders WHERE id = $1 FOR UPDATE", order_id)
            if not order:
                raise ValueError("Order not found")
            if order["status"] != "completed":
                raise ValueError("Only completed orders can be refunded")
            if order["payment_source"] == "telegram_stars":
                raise ValueError("Telegram Stars orders must be refunded through Telegram")
            user = await conn.fetchrow("SELECT * FROM users WHERE id = $1 FOR UPDATE", order["user_id"])
            if not user:
                raise ValueError("User not found")
            refund_amount = order["total_amount"]
            before = user["balance"]
            after = before + refund_amount
            await conn.execute("UPDATE users SET balance = $1, updated_at = now() WHERE id = $2", after, user["id"])
            updated = await conn.fetchrow(
                """
                UPDATE orders
                SET status = 'refunded', refund_reason = $1, refunded_at = now(), updated_at = now()
                WHERE id = $2
                RETURNING *
                """,
                reason,
                order_id,
            )
            await conn.execute(
                """
                INSERT INTO transactions (
                    user_id, type, amount, balance_before, balance_after,
                    reference_type, reference_id, description, created_by_admin_id
                )
                VALUES ($1, 'refund', $2, $3, $4, 'order', $5, $6, $7)
                """,
                user["id"],
                refund_amount,
                before,
                after,
                order_id,
                reason,
                admin_id,
            )
        await self._invalidate_user_order_cache(user["id"], user["telegram_id"])
        return dict(updated)

    async def reject(self, order_id: int, admin_id: int | None, reason: str, admin_note: str | None = None) -> dict[str, Any]:
        reason = (reason or "Rejected by admin").strip()
        async with self.db.transaction() as conn:
            order = await conn.fetchrow(
                """
                SELECT o.*, u.telegram_id
                FROM orders o
                JOIN users u ON u.id = o.user_id
                WHERE o.id = $1
                FOR UPDATE OF o
                """,
                order_id,
            )
            if not order:
                raise ValueError("Order not found")
            if order["status"] == "completed":
                raise ValueError("Completed orders must be refunded, not rejected")
            if order.get("ranger_idempotency_key"):
                raise ValueError("Supplier orders are resolved under Admin Panel > Supplier API")
            if order["payment_source"] == "telegram_stars":
                await conn.execute(
                    """
                    UPDATE stock_items
                    SET status = 'available', order_id = NULL
                    WHERE order_id = $1 AND status = 'reserved'
                    """,
                    order_id,
                )
            updated = await conn.fetchrow(
                """
                UPDATE orders
                SET status = 'rejected',
                    rejected_reason = $2,
                    rejected_at = now(),
                    updated_at = now()
                WHERE id = $1
                RETURNING *
                """,
                order_id,
                reason,
            )
            await conn.execute(
                """
                UPDATE topups
                SET status = 'rejected',
                    admin_id = $2,
                    admin_note = $3,
                    processed_at = now(),
                    updated_at = now()
                WHERE order_id = $1
                  AND status IN ('pending', 'waiting_review', 'awaiting_payment', 'pending_payment')
                """,
                order_id,
                admin_id,
                admin_note or reason,
            )
        await self._invalidate_user_order_cache(order["user_id"], order["telegram_id"])
        if order["payment_source"] == "telegram_stars":
            await self.products._invalidate_products()
        return dict(updated) | {"telegram_id": order["telegram_id"]}

    async def create_review(self, user_id: int, order_id: int, rating: int, comment: str | None) -> None:
        order = await self.db.fetchrow(
            """
            SELECT * FROM orders
            WHERE id = $1 AND user_id = $2 AND status = 'completed'
            """,
            order_id,
            user_id,
        )
        if not order:
            raise ValueError("Completed order not found")
        await self.db.execute(
            """
            INSERT INTO product_reviews (product_id, user_id, order_id, rating, comment)
            VALUES ($1, $2, $3, $4, $5)
            ON CONFLICT (order_id) DO UPDATE
            SET rating = EXCLUDED.rating, comment = EXCLUDED.comment, updated_at = now()
            """,
            order["product_id"],
            user_id,
            order_id,
            rating,
            comment,
        )
        await self.cache.delete(self.cache.key("products", "detail", order["product_id"]))

    async def dashboard_counts(self) -> dict[str, Any]:
        row = await self.db.fetchrow(
            """
            SELECT
                COUNT(*)::int AS total_orders,
                COALESCE(SUM(total_amount) FILTER (WHERE status = 'completed'), 0)::numeric AS revenue,
                COUNT(*) FILTER (WHERE created_at::date = CURRENT_DATE)::int AS orders_today,
                COALESCE(SUM(total_amount) FILTER (WHERE created_at::date = CURRENT_DATE AND status = 'completed'), 0)::numeric AS revenue_today
            FROM orders
            """
        )
        return dict(row) if row else {}
