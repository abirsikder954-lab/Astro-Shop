from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

from app.db.pool import Database
from app.db.records import row_to_dict, rows_to_dicts
from app.services.cache import RedisCache


class PaymentMethodService:
    def __init__(self, db: Database, cache: RedisCache):
        self.db = db
        self.cache = cache

    async def _invalidate_payment_methods(self) -> None:
        await self.cache.delete(self.cache.key("payment_methods", "active"))
        await self.cache.delete_pattern(self.cache.key("payment_methods", "active", "*"))

    @staticmethod
    def normalize_currency(currency: str) -> str:
        cleaned = re.sub(r"[^A-Za-z0-9]", "", (currency or "USD").strip()).upper()
        if not 2 <= len(cleaned) <= 12:
            raise ValueError("Payment currency must be 2-12 letters or numbers")
        return cleaned

    @staticmethod
    def normalize_exchange_rate(exchange_rate: Decimal) -> Decimal:
        try:
            rate = Decimal(str(exchange_rate)).quantize(Decimal("0.00000001"))
        except (InvalidOperation, ValueError):
            raise ValueError("Exchange rate must be a valid decimal number") from None
        if rate <= 0:
            raise ValueError("Exchange rate must be greater than zero")
        return rate

    @classmethod
    def quote(cls, amount_usd: Decimal, method: dict[str, Any]) -> dict[str, Any]:
        amount = Decimal(str(amount_usd)).quantize(Decimal("0.01"))
        rate = cls.normalize_exchange_rate(Decimal(str(method.get("exchange_rate") or "1")))
        currency = cls.normalize_currency(str(method.get("currency") or "USD"))
        converted = (amount * rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        return {
            "amount_usd": amount,
            "currency": currency,
            "exchange_rate": rate,
            "converted_amount": converted,
            "address": str(method.get("address") or "").strip(),
        }

    async def active(self) -> list[dict[str, Any]]:
        cache_key = self.cache.key("payment_methods", "active")
        cached = await self.cache.get_json(cache_key)
        if cached is not None:
            return cached
        rows = await self.db.fetch(
            """
            SELECT *
            FROM payment_methods
            WHERE is_active
            ORDER BY sort_order, name
            """
        )
        methods = rows_to_dicts(rows)
        for method in methods:
            await self.cache.set_json(self.cache.key("payment_methods", "active", method["id"]), method, ttl=300)
        await self.cache.set_json(cache_key, methods, ttl=300)
        return methods

    async def all(self) -> list[dict[str, Any]]:
        rows = await self.db.fetch("SELECT * FROM payment_methods ORDER BY sort_order, name")
        return rows_to_dicts(rows)

    async def get_active(self, method_id: int) -> dict[str, Any] | None:
        cache_key = self.cache.key("payment_methods", "active", method_id)
        cached = await self.cache.get_json(cache_key)
        if cached is not None:
            return cached
        row = await self.db.fetchrow(
            "SELECT * FROM payment_methods WHERE id = $1 AND is_active",
            method_id,
        )
        method = row_to_dict(row)
        if method:
            await self.cache.set_json(cache_key, method, ttl=300)
        return method

    async def create(
        self,
        name: str,
        emoji: str,
        address: str,
        instruction_text: str,
        note: str,
        currency: str,
        exchange_rate: Decimal,
        rate_note: str,
        minimum_amount: Decimal,
        maximum_amount: Decimal,
        is_active: bool,
        sort_order: int,
    ) -> dict[str, Any]:
        minimum = Decimal("0.00")
        maximum = Decimal("0.00")
        clean_currency = self.normalize_currency(currency)
        clean_rate = self.normalize_exchange_rate(exchange_rate)
        row = await self.db.fetchrow(
            """
            INSERT INTO payment_methods (
                name, emoji, address, instruction_text, note, currency, exchange_rate,
                rate_note, minimum_amount, maximum_amount, is_active, sort_order
            )
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)
            ON CONFLICT ((lower(name))) DO UPDATE
            SET name = EXCLUDED.name,
                emoji = EXCLUDED.emoji,
                address = EXCLUDED.address,
                instruction_text = EXCLUDED.instruction_text,
                note = EXCLUDED.note,
                currency = EXCLUDED.currency,
                exchange_rate = EXCLUDED.exchange_rate,
                rate_note = EXCLUDED.rate_note,
                minimum_amount = EXCLUDED.minimum_amount,
                maximum_amount = EXCLUDED.maximum_amount,
                is_active = EXCLUDED.is_active,
                sort_order = EXCLUDED.sort_order,
                updated_at = now()
            RETURNING *
            """,
            name.strip(),
            emoji.strip() or "💳",
            address.strip(),
            instruction_text.strip(),
            note.strip(),
            clean_currency,
            clean_rate,
            rate_note.strip(),
            minimum,
            maximum,
            is_active,
            sort_order,
        )
        await self._invalidate_payment_methods()
        return dict(row)

    async def update(
        self,
        method_id: int,
        name: str,
        emoji: str,
        address: str,
        instruction_text: str,
        note: str,
        currency: str,
        exchange_rate: Decimal,
        rate_note: str,
        minimum_amount: Decimal,
        maximum_amount: Decimal,
        is_active: bool,
        sort_order: int,
    ) -> dict[str, Any]:
        minimum = Decimal("0.00")
        maximum = Decimal("0.00")
        clean_currency = self.normalize_currency(currency)
        clean_rate = self.normalize_exchange_rate(exchange_rate)
        duplicate = await self.db.fetchval(
            "SELECT id FROM payment_methods WHERE lower(name) = lower($1) AND id <> $2",
            name.strip(),
            method_id,
        )
        if duplicate:
            raise ValueError("Payment method name already exists")
        row = await self.db.fetchrow(
            """
            UPDATE payment_methods
            SET name = $2,
                emoji = $3,
                address = $4,
                instruction_text = $5,
                note = $6,
                currency = $7,
                exchange_rate = $8,
                rate_note = $9,
                minimum_amount = $10,
                maximum_amount = $11,
                is_active = $12,
                sort_order = $13,
                updated_at = now()
            WHERE id = $1
            RETURNING *
            """,
            method_id,
            name.strip(),
            emoji.strip() or "💳",
            address.strip(),
            instruction_text.strip(),
            note.strip(),
            clean_currency,
            clean_rate,
            rate_note.strip(),
            minimum,
            maximum,
            is_active,
            sort_order,
        )
        if not row:
            raise ValueError("Payment method not found")
        await self._invalidate_payment_methods()
        return dict(row)

    async def delete(self, method_id: int) -> None:
        await self.db.execute("DELETE FROM payment_methods WHERE id = $1", method_id)
        await self._invalidate_payment_methods()
