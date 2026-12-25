from __future__ import annotations

import secrets
import time
import logging
from decimal import Decimal
from typing import Any

import asyncpg

from app.core.config import Settings
from app.db.pool import Database
from app.db.records import rows_to_dicts
from app.services.cache import RedisCache
from app.services.payments import PaymentMethodService
from app.services.products import ProductService
from app.services.referrals import ReferralService
from app.services.stars import StarsPaymentService
from app.services.users import UserService

logger = logging.getLogger(__name__)


class DuplicateTransactionError(ValueError):
    def __init__(self, existing: dict[str, Any]):
        super().__init__("DUPLICATE_TXID")
        self.existing = existing


class DepositService:
    def __init__(
        self,
        db: Database,
        cache: RedisCache,
        settings: Settings,
        users: UserService,
        referrals: ReferralService,
        payments: PaymentMethodService,
        products: ProductService,
        stars: StarsPaymentService,
    ):
        self.db = db
        self.cache = cache
        self.settings = settings
        self.users = users
        self.referrals = referrals
        self.payments = payments
        self.products = products
        self.stars = stars

    async def _invalidate_user_payment_cache(self, user_id: int, telegram_id: int | None = None) -> None:
        await self.cache.delete_pattern(self.cache.key("topups", "history", user_id, "*"))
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

    async def _safe_stars_cache_invalidation(self, user_id: int, telegram_id: int | None = None) -> None:
        try:
            await self._invalidate_user_payment_cache(user_id, telegram_id)
        except Exception as exc:
            logger.warning(
                "STARS_BALANCE_CACHE_INVALIDATION_FAILED user_id=%s error=%s",
                user_id,
                type(exc).__name__,
            )

    async def global_minimum_amount(self) -> Decimal:
        return Decimal("0.00")

    async def pending_deposit_count(self, user_id: int) -> int:
        value = await self.db.fetchval(
            """
            SELECT COUNT(*)::int
            FROM topups
            WHERE user_id = $1
              AND purpose = 'balance'
              AND status IN ('pending_payment', 'pending', 'waiting_review', 'awaiting_payment')
              AND (status <> 'pending_payment' OR created_at >= now() - interval '15 minutes')
            """,
            user_id,
        )
        return int(value or 0)

    @staticmethod
    def _reference_code() -> str:
        return f"DEP_{int(time.time())}_{secrets.randbelow(9000) + 1000}"

    @staticmethod
    def _normalize_transaction_id(transaction_id: str) -> str:
        txid = (transaction_id or "").strip()
        if not txid:
            raise ValueError("Transaction ID is required")
        return txid

    @staticmethod
    def _is_unique_txid_violation(exc: BaseException) -> bool:
        constraint = str(getattr(exc, "constraint_name", "") or "")
        return constraint == "topups_unique_pending_txid_idx" or "topups_unique_pending_txid_idx" in str(exc)

    async def get_by_method_and_transaction_id(self, method: str, transaction_id: str) -> dict[str, Any] | None:
        txid = self._normalize_transaction_id(transaction_id)
        method_name = (method or "").strip()
        if not method_name:
            return None
        row = await self.db.fetchrow(
            """
            SELECT id, user_id, method, transaction_id, status, purpose, order_id, amount, created_at, reference_code
            FROM topups
            WHERE lower(trim(method)) = lower(trim($1))
              AND transaction_id = $2
            ORDER BY
              CASE
                WHEN status IN ('pending', 'waiting_review', 'awaiting_payment', 'pending_payment') THEN 0
                WHEN status IN ('approved', 'completed') THEN 1
                WHEN status = 'rejected' THEN 2
                ELSE 3
              END,
              created_at DESC,
              id DESC
            LIMIT 1
            """,
            method_name,
            txid,
        )
        return dict(row) if row else None

    async def _raise_duplicate_if_exists(
        self,
        method: str,
        transaction_id: str,
        *,
        exclude_topup_id: int | None = None,
    ) -> None:
        existing = await self.get_by_method_and_transaction_id(method, transaction_id)
        if existing and int(existing["id"]) != int(exclude_topup_id or 0):
            raise DuplicateTransactionError(existing)

    async def _duplicate_from_unique_violation(self, method: str, transaction_id: str) -> DuplicateTransactionError:
        existing = await self.get_by_method_and_transaction_id(method, transaction_id)
        if existing:
            return DuplicateTransactionError(existing)
        return DuplicateTransactionError(
            {
                "id": 0,
                "user_id": 0,
                "method": method,
                "transaction_id": self._normalize_transaction_id(transaction_id),
                "status": "submitted",
                "purpose": "balance",
                "order_id": None,
                "amount": Decimal("0.00"),
                "created_at": None,
                "reference_code": None,
            }
        )

    async def create_pending_payment_reference(
        self,
        user_id: int,
        amount: Decimal,
        payment_method_id: int,
    ) -> dict[str, Any]:
        method = await self.payments.get_active(payment_method_id)
        if not method:
            raise ValueError("Unsupported payment method")
        amount = Decimal(str(amount)).quantize(Decimal("0.01"))
        if amount <= 0:
            raise ValueError("Amount must be greater than zero")
        if await self.pending_deposit_count(user_id) >= 2:
            raise ValueError("PENDING_DEPOSIT_LIMIT")
        quote = self.payments.quote(amount, method)
        for _ in range(3):
            reference_code = self._reference_code()
            row = await self.db.fetchrow(
                """
                INSERT INTO topups (
                    user_id, amount, method, payment_method_id, transaction_id,
                    status, purpose, payment_currency, payment_amount,
                    exchange_rate_snapshot, payment_address_snapshot, reference_code
                )
                VALUES ($1, $2, $3, $4, $5, 'pending_payment', 'balance', $6, $7, $8, $9, $10)
                ON CONFLICT DO NOTHING
                RETURNING *
                """,
                user_id,
                amount,
                method["name"],
                method["id"],
                reference_code,
                quote["currency"],
                quote["converted_amount"],
                quote["exchange_rate"],
                quote["address"],
                reference_code,
            )
            if row:
                await self._invalidate_user_payment_cache(user_id)
                return dict(row)
        raise ValueError("Unable to create deposit reference")

    async def cancel_pending_payment_reference(self, topup_id: int | None, user_id: int) -> None:
        if not topup_id:
            return
        await self.db.execute(
            """
            UPDATE topups
            SET status = 'cancelled', updated_at = now()
            WHERE id = $1 AND user_id = $2 AND status = 'pending_payment'
            """,
            int(topup_id),
            user_id,
        )
        await self._invalidate_user_payment_cache(user_id)

    async def cleanup_expired_stars_balance(self) -> int:
        rows = await self.db.fetch(
            """
            UPDATE topups
            SET status = 'cancelled',
                admin_note = 'Telegram Stars add balance invoice expired',
                updated_at = now()
            WHERE purpose = 'balance'
              AND method = 'Telegram Stars Pay'
              AND status = 'awaiting_payment'
              AND telegram_payment_charge_id IS NULL
              AND created_at < now() - interval '15 minutes'
            RETURNING user_id
            """
        )
        for user_id in {int(row["user_id"]) for row in rows}:
            await self._safe_stars_cache_invalidation(user_id)
        return len(rows)

    async def create_pending_stars_balance(self, user_id: int, amount: Decimal) -> dict[str, Any]:
        config = await self.stars.config()
        if not config["enabled"]:
            raise ValueError("STARS_DISABLED")
        amount = Decimal(str(amount)).quantize(Decimal("0.01"))
        if amount <= 0:
            raise ValueError("Amount must be greater than zero")
        stars_amount = self.stars.calculate_amount(amount, config)
        payload = f"stars_bal_{secrets.token_urlsafe(24)}"
        async with self.db.transaction() as conn:
            user = await conn.fetchrow("SELECT * FROM users WHERE id = $1 FOR UPDATE", user_id)
            if not user or user["is_banned"]:
                raise ValueError("Account unavailable")
            superseded = await conn.fetch(
                """
                SELECT id, stars_instruction_message_id, stars_cancel_message_id,
                       stars_invoice_message_id
                FROM topups
                WHERE user_id = $1
                  AND purpose = 'balance'
                  AND method = 'Telegram Stars Pay'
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
                    UPDATE topups
                    SET status = 'cancelled',
                        admin_note = 'Superseded by a newer Telegram Stars add balance invoice',
                        updated_at = now()
                    WHERE id = ANY($1::bigint[])
                      AND status = 'awaiting_payment'
                      AND telegram_payment_charge_id IS NULL
                    """,
                    superseded_ids,
                )
            topup = await conn.fetchrow(
                """
                INSERT INTO topups (
                    user_id, amount, method, transaction_id, status, purpose,
                    payment_currency, payment_amount, exchange_rate_snapshot,
                    reference_code, stars_amount, stars_currency, stars_rate,
                    stars_rounding_mode, stars_invoice_payload
                )
                VALUES (
                    $1::bigint, $2::numeric, 'Telegram Stars Pay', $3::text,
                    'awaiting_payment', 'balance', 'XTR', $4::numeric,
                    $5::numeric, $6::text, $7::integer, 'XTR', $5::numeric,
                    $8::text, $3::text
                )
                RETURNING *
                """,
                user_id,
                amount,
                payload,
                Decimal(stars_amount),
                Decimal(str(config["per_usd"])),
                self._reference_code(),
                stars_amount,
                config["rounding_mode"],
            )
        await self._safe_stars_cache_invalidation(user_id, int(user["telegram_id"]))
        return dict(topup) | {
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

    async def validate_stars_balance_checkout(
        self,
        *,
        payload: str,
        telegram_id: int,
        currency: str,
        total_amount: int,
    ) -> dict[str, Any]:
        if not await self.stars.enabled():
            raise ValueError("Telegram Stars Pay is currently disabled")
        row = await self.db.fetchrow(
            """
            SELECT t.*, u.telegram_id, u.is_banned
            FROM topups t
            JOIN users u ON u.id = t.user_id
            WHERE t.stars_invoice_payload = $1
              AND t.purpose = 'balance'
              AND t.method = 'Telegram Stars Pay'
            """,
            payload,
        )
        if not row or int(row["telegram_id"]) != int(telegram_id):
            raise ValueError("Invalid Stars add balance invoice")
        if row["is_banned"] or row["status"] != "awaiting_payment" or row["telegram_payment_charge_id"]:
            raise ValueError("Stars add balance invoice is no longer payable")
        if currency != "XTR" or int(total_amount) != int(row["stars_amount"] or 0):
            raise ValueError("Stars add balance invoice amount mismatch")
        return dict(row)

    async def complete_stars_balance(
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
                    "SELECT user_id FROM topups WHERE stars_invoice_payload = $1",
                    payload,
                )
                if not identity:
                    raise ValueError("Invalid Stars add balance payload")
                user = await conn.fetchrow(
                    "SELECT * FROM users WHERE id = $1 FOR UPDATE",
                    identity["user_id"],
                )
                topup = await conn.fetchrow(
                    """
                    SELECT *
                    FROM topups
                    WHERE stars_invoice_payload = $1
                      AND purpose = 'balance'
                      AND method = 'Telegram Stars Pay'
                    FOR UPDATE
                    """,
                    payload,
                )
                if not user or not topup or int(user["telegram_id"]) != int(telegram_id):
                    raise ValueError("Invalid Stars add balance payload")
                if topup["telegram_payment_charge_id"]:
                    if (
                        topup["telegram_payment_charge_id"] == telegram_charge_id
                        and topup["status"] in {"approved", "completed"}
                    ):
                        return dict(topup) | {
                            "already_processed": True,
                            "new_balance": user["balance"],
                            "telegram_id": user["telegram_id"],
                        }
                    raise ValueError("Stars add balance payment already processed")
                if user["is_banned"] or topup["status"] != "awaiting_payment":
                    raise ValueError("Stars add balance invoice is no longer payable")
                if currency != "XTR" or int(total_amount) != int(topup["stars_amount"] or 0):
                    raise ValueError("Stars add balance payment amount mismatch")
                duplicate_charge = await conn.fetchval(
                    "SELECT id FROM topups WHERE telegram_payment_charge_id = $1 AND id <> $2",
                    telegram_charge_id,
                    topup["id"],
                )
                if duplicate_charge:
                    raise ValueError("Duplicate Telegram Stars charge")
                before = Decimal(str(user["balance"]))
                after = before + Decimal(str(topup["amount"]))
                await conn.execute(
                    "UPDATE users SET balance = $1, updated_at = now() WHERE id = $2",
                    after,
                    user["id"],
                )
                completed = await conn.fetchrow(
                    """
                    UPDATE topups
                    SET status = 'approved',
                        transaction_id = $2,
                        telegram_payment_charge_id = $2,
                        provider_payment_charge_id = NULLIF($3, ''),
                        stars_paid_at = now(),
                        processed_at = now(),
                        updated_at = now()
                    WHERE id = $1
                    RETURNING *
                    """,
                    topup["id"],
                    telegram_charge_id,
                    provider_charge_id or "",
                )
                await conn.execute(
                    """
                    INSERT INTO transactions (
                        user_id, type, amount, balance_before, balance_after,
                        reference_type, reference_id, description
                    )
                    VALUES ($1, 'deposit', $2, $3, $4, 'topup', $5, $6)
                    """,
                    user["id"],
                    topup["amount"],
                    before,
                    after,
                    topup["id"],
                    f"Telegram Stars add balance ({total_amount} XTR)",
                )
                referral_reward = await self.referrals.reward_referrer_once(
                    conn,
                    user["id"],
                    "topup",
                    topup["id"],
                )
        except asyncpg.exceptions.UniqueViolationError as exc:
            if "idx_topups_telegram_payment_charge_id" in str(exc):
                raise ValueError("Duplicate Telegram Stars charge") from None
            raise
        await self._safe_stars_cache_invalidation(int(user["id"]), int(user["telegram_id"]))
        if referral_reward:
            try:
                await self.cache.delete(
                    self.cache.key("user", referral_reward["telegram_id"]),
                    self.cache.key("user", "telegram", referral_reward["telegram_id"]),
                )
            except Exception as exc:
                logger.warning(
                    "STARS_BALANCE_REFERRAL_CACHE_INVALIDATION_FAILED topup_id=%s error=%s",
                    topup["id"],
                    type(exc).__name__,
                )
        return dict(completed) | {
            "new_balance": after,
            "telegram_id": user["telegram_id"],
            "referral_reward": referral_reward,
        }

    async def save_stars_balance_message_ids(
        self,
        topup_id: int,
        user_id: int,
        *,
        instruction_message_id: int | None,
        invoice_message_id: int | None,
        cancel_message_id: int | None,
    ) -> None:
        await self.db.execute(
            """
            UPDATE topups
            SET stars_instruction_message_id = $3,
                stars_invoice_message_id = $4,
                stars_cancel_message_id = $5,
                updated_at = now()
            WHERE id = $1
              AND user_id = $2
              AND purpose = 'balance'
              AND method = 'Telegram Stars Pay'
              AND status = 'awaiting_payment'
              AND telegram_payment_charge_id IS NULL
            """,
            topup_id,
            user_id,
            instruction_message_id,
            invoice_message_id,
            cancel_message_id,
        )

    async def cancel_pending_stars_balance(
        self,
        topup_id: int,
        user_id: int,
        reason: str = "Telegram Stars add balance payment cancelled by user",
    ) -> dict[str, Any]:
        async with self.db.transaction() as conn:
            topup = await conn.fetchrow(
                """
                SELECT * FROM topups
                WHERE id = $1 AND user_id = $2
                  AND purpose = 'balance'
                  AND method = 'Telegram Stars Pay'
                FOR UPDATE
                """,
                topup_id,
                user_id,
            )
            if not topup:
                raise ValueError("Stars add balance request not found")
            if topup["telegram_payment_charge_id"] or topup["status"] in {"approved", "completed"}:
                return dict(topup) | {"cancelled": False, "already_paid": True}
            if topup["status"] != "awaiting_payment":
                return dict(topup) | {"cancelled": False, "already_paid": False}
            updated = await conn.fetchrow(
                """
                UPDATE topups
                SET status = 'cancelled', admin_note = $2, updated_at = now()
                WHERE id = $1
                RETURNING *
                """,
                topup_id,
                reason,
            )
        await self._safe_stars_cache_invalidation(user_id)
        return dict(updated) | {"cancelled": True, "already_paid": False}

    async def expire_stars_balance(self, topup_id: int) -> bool:
        row = await self.db.fetchrow(
            """
            UPDATE topups
            SET status = 'cancelled',
                admin_note = 'Telegram Stars add balance invoice expired',
                updated_at = now()
            WHERE id = $1
              AND purpose = 'balance'
              AND method = 'Telegram Stars Pay'
              AND status = 'awaiting_payment'
              AND telegram_payment_charge_id IS NULL
              AND created_at < now() - interval '15 minutes'
            RETURNING user_id
            """,
            topup_id,
        )
        if not row:
            return False
        await self._safe_stars_cache_invalidation(int(row["user_id"]))
        return True

    async def record_rejected_stars_balance_refund(
        self,
        *,
        payload: str,
        telegram_id: int,
        telegram_charge_id: str,
        provider_charge_id: str | None,
    ) -> dict[str, Any] | None:
        try:
            row = await self.db.fetchrow(
                """
                UPDATE topups t
                SET status = 'failed',
                    telegram_payment_charge_id = COALESCE(t.telegram_payment_charge_id, $3),
                    provider_payment_charge_id = COALESCE(
                        t.provider_payment_charge_id, NULLIF($4, '')
                    ),
                    stars_paid_at = COALESCE(t.stars_paid_at, now()),
                    stars_refunded_at = now(),
                    processed_at = now(),
                    updated_at = now()
                FROM users u
                WHERE t.user_id = u.id
                  AND t.stars_invoice_payload = $1
                  AND u.telegram_id = $2
                  AND t.purpose = 'balance'
                  AND t.method = 'Telegram Stars Pay'
                  AND t.status NOT IN ('approved', 'completed')
                RETURNING t.*
                """,
                payload,
                telegram_id,
                telegram_charge_id,
                provider_charge_id or "",
            )
        except asyncpg.exceptions.UniqueViolationError:
            return None
        if row:
            await self._safe_stars_cache_invalidation(int(row["user_id"]), telegram_id)
        return dict(row) if row else None

    async def submit_pending_payment(
        self,
        topup_id: int,
        user_id: int,
        transaction_id: str,
        screenshot_file_id: str | None = None,
        user_note: str | None = None,
    ) -> dict[str, Any]:
        txid = self._normalize_transaction_id(transaction_id)
        session = await self.db.fetchrow(
            """
            SELECT id, method, transaction_id, status
            FROM topups
            WHERE id = $1
              AND user_id = $2
              AND purpose = 'balance'
            """,
            int(topup_id),
            user_id,
        )
        if not session:
            raise ValueError("Payment session expired")
        if session["status"] != "pending_payment":
            existing = await self.get_by_method_and_transaction_id(session["method"], txid)
            if existing:
                raise DuplicateTransactionError(existing)
            raise ValueError("Payment session expired")
        await self._raise_duplicate_if_exists(session["method"], txid, exclude_topup_id=int(topup_id))
        try:
            row = await self.db.fetchrow(
                """
                UPDATE topups
                SET transaction_id = $3,
                    screenshot_file_id = $4,
                    user_note = $5,
                    status = 'pending',
                    updated_at = now()
                WHERE id = $1
                  AND user_id = $2
                  AND status = 'pending_payment'
                  AND purpose = 'balance'
                RETURNING *
                """,
                int(topup_id),
                user_id,
                txid,
                screenshot_file_id,
                (user_note or "").strip() or None,
            )
        except asyncpg.exceptions.UniqueViolationError as exc:
            if self._is_unique_txid_violation(exc):
                duplicate = await self._duplicate_from_unique_violation(session["method"], txid)
                raise duplicate from None
            raise
        if not row:
            raise ValueError("Payment session expired")
        await self._invalidate_user_payment_cache(user_id)
        return dict(row)

    async def create_pending(
        self,
        user_id: int,
        amount: Decimal,
        payment_method_id: int,
        transaction_id: str,
        screenshot_file_id: str | None = None,
        user_note: str | None = None,
        purpose: str = "balance",
        order_id: int | None = None,
    ) -> dict[str, Any]:
        method = await self.payments.get_active(payment_method_id)
        if not method:
            raise ValueError("Unsupported payment method")
        txid = self._normalize_transaction_id(transaction_id)
        amount = Decimal(str(amount)).quantize(Decimal("0.01"))
        if amount <= 0:
            raise ValueError("Amount must be greater than zero")
        quote = self.payments.quote(amount, method)
        if purpose not in {"balance", "order"}:
            raise ValueError("Invalid payment purpose")
        if purpose == "order" and not order_id:
            raise ValueError("Order reference is required")
        if purpose == "balance" and await self.pending_deposit_count(user_id) >= 2:
            raise ValueError("PENDING_DEPOSIT_LIMIT")
        await self._raise_duplicate_if_exists(method["name"], txid)
        try:
            row = await self.db.fetchrow(
                """
                INSERT INTO topups (
                    user_id, amount, method, payment_method_id, transaction_id,
                    screenshot_file_id, user_note, status, purpose, order_id,
                    payment_currency, payment_amount, exchange_rate_snapshot, payment_address_snapshot,
                    reference_code
                )
                VALUES ($1, $2, $3, $4, $5, $6, $7, 'pending', $8, $9, $10, $11, $12, $13, $14)
                RETURNING *
                """,
                user_id,
                amount,
                method["name"],
                method["id"],
                txid,
                screenshot_file_id,
                (user_note or "").strip() or None,
                purpose,
                order_id,
                quote["currency"],
                quote["converted_amount"],
                quote["exchange_rate"],
                quote["address"],
                self._reference_code() if purpose == "balance" else None,
            )
        except asyncpg.exceptions.UniqueViolationError as exc:
            if self._is_unique_txid_violation(exc):
                duplicate = await self._duplicate_from_unique_violation(method["name"], txid)
                raise duplicate from None
            raise
        await self._invalidate_user_payment_cache(user_id)
        return dict(row)

    async def pending(self) -> list[dict[str, Any]]:
        rows = await self.db.fetch(
            """
            SELECT t.*, u.telegram_id, u.username, u.first_name,
                   pm.emoji AS payment_emoji,
                   pm.address AS payment_address,
                   pm.currency AS method_currency,
                   pm.exchange_rate AS method_exchange_rate,
                   pm.note AS payment_note,
                   o.product_id,
                   p.name AS product_name
            FROM topups t
            JOIN users u ON u.id = t.user_id
            LEFT JOIN payment_methods pm ON pm.id = t.payment_method_id
            LEFT JOIN orders o ON o.id = t.order_id
            LEFT JOIN products p ON p.id = o.product_id
            WHERE t.status IN ('pending', 'waiting_review')
              AND t.deleted_at IS NULL
            ORDER BY t.created_at ASC
            """
        )
        return rows_to_dicts(rows)

    async def logs(self, query: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        rows = await self.db.fetch(
            """
            SELECT t.*, u.telegram_id, u.username,
                   pm.emoji AS payment_emoji,
                   pm.currency AS method_currency,
                   pm.exchange_rate AS method_exchange_rate,
                   p.name AS product_name
            FROM topups t
            JOIN users u ON u.id = t.user_id
            LEFT JOIN payment_methods pm ON pm.id = t.payment_method_id
            LEFT JOIN orders o ON o.id = t.order_id
            LEFT JOIN products p ON p.id = o.product_id
            WHERE ($1::text IS NULL OR t.transaction_id ILIKE $1 OR u.username ILIKE $1 OR u.telegram_id::text = $2)
              AND t.deleted_at IS NULL
              AND t.status IN ('pending', 'waiting_review', 'approved', 'completed', 'paid', 'rejected')
            ORDER BY t.created_at DESC
            LIMIT $3
            """,
            f"%{query}%" if query else None,
            query or "",
            limit,
        )
        return rows_to_dicts(rows)

    async def _complete_direct_order(self, conn: Any, topup: Any, user: Any) -> dict[str, Any]:
        order = await conn.fetchrow(
            """
            SELECT o.*, p.name AS product_name, p.duration_days, p.variant_name
            FROM orders o
            JOIN products p ON p.id = o.product_id
            WHERE o.id = $1 AND o.user_id = $2
            FOR UPDATE OF o, p
            """,
            topup["order_id"],
            user["id"],
        )
        if not order:
            raise ValueError("Linked order not found")
        if order["status"] not in {"pending", "unpaid", "awaiting_payment", "waiting_review"}:
            raise ValueError("Linked order is already processed")
        quantity = int(order["quantity"] or 1)
        stock_rows = await conn.fetch(
            """
            SELECT *
            FROM stock_items
            WHERE product_id = $1 AND status = 'available'
            ORDER BY id
            LIMIT $2
            FOR UPDATE SKIP LOCKED
            """,
            order["product_id"],
            quantity,
        )
        if len(stock_rows) < quantity:
            reason = "Out of stock at payment approval"
            rejected_order = await conn.fetchrow(
                """
                UPDATE orders
                SET status = 'rejected', rejected_reason = $1, rejected_at = now(), updated_at = now()
                WHERE id = $2
                RETURNING *
                """,
                reason,
                order["id"],
            )
            return {
                "rejected": True,
                "reason": reason,
                "order": dict(rejected_order),
                "product_name": order["product_name"],
            }
        stock_ids = [row["id"] for row in stock_rows]
        delivered_payload = "\n\n---\n\n".join(str(row["payload"]) for row in stock_rows)
        completed_order = await conn.fetchrow(
            """
            UPDATE orders
            SET status = 'completed',
                stock_item_id = $1,
                delivered_payload = $2,
                completed_at = now(),
                updated_at = now()
            WHERE id = $3
            RETURNING *
            """,
            stock_ids[0],
            delivered_payload,
            order["id"],
        )
        await conn.execute(
            """
            UPDATE stock_items
            SET status = 'sold', order_id = $1, sold_at = now()
            WHERE id = ANY($2::bigint[])
            """,
            order["id"],
            stock_ids,
        )
        stock_out_notification = await self.products.claim_stock_out_notification(
            conn,
            order["product_id"],
            order["id"],
        )
        await conn.execute(
            """
            INSERT INTO transactions (
                user_id, type, amount, balance_before, balance_after,
                reference_type, reference_id, description
            )
            VALUES ($1, 'purchase', $2, $3, $3, 'order', $4, $5)
            """,
            user["id"],
            -order["total_amount"],
            user["balance"],
            order["id"],
            f"Direct payment purchase: {order['product_name']} x{quantity}",
        )
        referral_reward = await self.referrals.reward_referrer_once(conn, user["id"], "order", order["id"])
        return {
            "rejected": False,
            "order": dict(completed_order),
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
                    "buyer_telegram_id": user["telegram_id"],
                    "buyer_username": user["username"],
                }
                if stock_out_notification
                else None
            ),
        }

    async def approve(self, topup_id: int, admin_id: int | None, note: str | None = None) -> dict[str, Any]:
        async with self.db.transaction() as conn:
            topup = await conn.fetchrow("SELECT * FROM topups WHERE id = $1 FOR UPDATE", topup_id)
            if not topup:
                raise ValueError("Payment request not found")
            if topup["status"] not in {"pending", "waiting_review"}:
                raise ValueError("Payment request already processed")
            user = await conn.fetchrow("SELECT * FROM users WHERE id = $1 FOR UPDATE", topup["user_id"])
            if not user or user["is_banned"]:
                raise ValueError("Account unavailable")

            if topup["purpose"] == "order" and topup["order_id"]:
                completion = await self._complete_direct_order(conn, topup, user)
                if completion["rejected"]:
                    updated = await conn.fetchrow(
                        """
                        UPDATE topups
                        SET status = 'rejected', admin_id = $1, admin_note = $2, processed_at = now(), updated_at = now()
                        WHERE id = $3
                        RETURNING *
                        """,
                        admin_id,
                        completion["reason"],
                        topup_id,
                    )
                    await self.cache.delete(self.cache.key("categories"))
                    await self.cache.delete_pattern(self.cache.key("products", "*"))
                    await self.cache.delete_pattern(self.cache.key("reseller", "products", "*"))
                    await self.cache.delete_pattern(self.cache.key("reseller", "plans", "*"))
                    await self.cache.delete_pattern(self.cache.key("reseller", "product", "*"))
                    await self.cache.delete_pattern(self.cache.key("reseller", "dashboard", "*"))
                    await self._invalidate_user_payment_cache(user["id"], user["telegram_id"])
                    return dict(updated) | {
                        "telegram_id": user["telegram_id"],
                        "direct_order": True,
                        "order_rejected": True,
                        "rejection_reason": completion["reason"],
                        "product_name": completion["product_name"],
                    }
                updated = await conn.fetchrow(
                    """
                    UPDATE topups
                    SET status = 'approved', admin_id = $1, admin_note = $2, processed_at = now(), updated_at = now()
                    WHERE id = $3
                    RETURNING *
                    """,
                    admin_id,
                    note,
                    topup_id,
                )
                referral_reward = completion.get("referral_reward")
                await self.cache.delete(self.cache.key("categories"))
                await self.cache.delete_pattern(self.cache.key("products", "*"))
                await self.cache.delete_pattern(self.cache.key("reseller", "products", "*"))
                await self.cache.delete_pattern(self.cache.key("reseller", "plans", "*"))
                await self.cache.delete_pattern(self.cache.key("reseller", "product", "*"))
                await self.cache.delete_pattern(self.cache.key("reseller", "dashboard", "*"))
                await self._invalidate_user_payment_cache(user["id"], user["telegram_id"])
                if referral_reward:
                    await self.cache.delete(self.cache.key("user", referral_reward["telegram_id"]))
                return dict(updated) | {
                    "telegram_id": user["telegram_id"],
                    "new_balance": user["balance"],
                    "direct_order": True,
                    "order_rejected": False,
                    "order": completion["order"],
                    "product_name": completion["product_name"],
                    "duration_days": completion["duration_days"],
                    "variant_name": completion.get("variant_name"),
                    "delivered_payload": completion["delivered_payload"],
                    "referral_reward": referral_reward,
                    "stock_out_event": completion.get("stock_out_event"),
                }

            before = user["balance"]
            amount = topup["amount"]
            after = before + amount
            await conn.execute("UPDATE users SET balance = $1, updated_at = now() WHERE id = $2", after, user["id"])
            updated = await conn.fetchrow(
                """
                UPDATE topups
                SET status = 'approved', admin_id = $1, admin_note = $2, processed_at = now(), updated_at = now()
                WHERE id = $3
                RETURNING *
                """,
                admin_id,
                note,
                topup_id,
            )
            await conn.execute(
                """
                INSERT INTO transactions (
                    user_id, type, amount, balance_before, balance_after,
                    reference_type, reference_id, description, created_by_admin_id
                )
                VALUES ($1, 'deposit', $2, $3, $4, 'topup', $5, $6, $7)
                """,
                user["id"],
                amount,
                before,
                after,
                topup_id,
                f"Approved {topup['method']} add balance request",
                admin_id,
            )
            referral_reward = await self.referrals.reward_referrer_once(conn, user["id"], "topup", topup_id)
        await self._invalidate_user_payment_cache(user["id"], user["telegram_id"])
        await self.cache.delete(self.cache.key("categories"))
        await self.cache.delete_pattern(self.cache.key("products", "*"))
        await self.cache.delete_pattern(self.cache.key("reseller", "products", "*"))
        await self.cache.delete_pattern(self.cache.key("reseller", "plans", "*"))
        await self.cache.delete_pattern(self.cache.key("reseller", "product", "*"))
        await self.cache.delete_pattern(self.cache.key("reseller", "dashboard", "*"))
        if referral_reward:
            await self.cache.delete(self.cache.key("user", referral_reward["telegram_id"]))
        return dict(updated) | {
            "new_balance": after,
            "telegram_id": user["telegram_id"],
            "referral_reward": referral_reward,
            "direct_order": False,
        }

    async def reject(self, topup_id: int, admin_id: int | None, note: str) -> dict[str, Any]:
        async with self.db.transaction() as conn:
            row = await conn.fetchrow(
                """
                UPDATE topups
                SET status = 'rejected', admin_id = $1, admin_note = $2, processed_at = now(), updated_at = now()
                WHERE id = $3 AND status IN ('pending', 'waiting_review')
                RETURNING *
                """,
                admin_id,
                note,
                topup_id,
            )
            if not row:
                raise ValueError("Pending payment request not found")
            if row["purpose"] == "order" and row["order_id"]:
                await conn.execute(
                    """
                    UPDATE orders
                    SET status = 'rejected', rejected_reason = $1, rejected_at = now(), updated_at = now()
                    WHERE id = $2 AND status IN ('pending', 'unpaid', 'awaiting_payment', 'waiting_review')
                    """,
                    note,
                    row["order_id"],
                )
        await self._invalidate_user_payment_cache(row["user_id"])
        return dict(row)

    async def dashboard_counts(self) -> dict[str, Any]:
        row = await self.db.fetchrow(
            """
            SELECT
                COUNT(*) FILTER (WHERE status IN ('pending', 'waiting_review'))::int AS pending_deposits,
                COUNT(*) FILTER (
                    WHERE status IN ('pending', 'waiting_review', 'approved', 'completed', 'paid', 'rejected')
                )::int AS total_deposits,
                COUNT(*) FILTER (WHERE status = 'approved')::int AS approved_deposits,
                COALESCE(SUM(amount) FILTER (WHERE status = 'approved'), 0)::numeric AS approved_total,
                COALESCE(SUM(amount) FILTER (WHERE status = 'approved' AND created_at::date = CURRENT_DATE), 0)::numeric AS approved_today
            FROM topups
            WHERE purpose = 'balance'
              AND deleted_at IS NULL
            """
        )
        return dict(row) if row else {}
