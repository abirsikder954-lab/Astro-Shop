from __future__ import annotations

import json
from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP
from typing import Any

from app.db.pool import Database
from app.services.cache import RedisCache


class StarsPaymentService:
    KEYS = (
        "telegram_stars.enabled",
        "telegram_stars.per_usd",
        "telegram_stars.rounding_mode",
        "telegram_stars.min_amount",
        "telegram_stars.instruction_text",
    )
    DEFAULT_INSTRUCTION = (
        "Tap the invoice button below and complete the payment using Telegram Stars. "
        "After successful payment, your order will be delivered automatically."
    )

    def __init__(self, db: Database, cache: RedisCache):
        self.db = db
        self.cache = cache

    @staticmethod
    def _decode(value: Any) -> Any:
        if isinstance(value, str):
            try:
                return json.loads(value)
            except json.JSONDecodeError:
                return value
        return value

    @staticmethod
    def _as_bool(value: Any) -> bool:
        value = StarsPaymentService._decode(value)
        return value is True or str(value).strip().casefold() in {"1", "true", "yes", "on"}

    @staticmethod
    def _positive_decimal(value: Any, label: str) -> Decimal:
        try:
            result = Decimal(str(value))
        except (InvalidOperation, ValueError):
            raise ValueError(f"Invalid {label}") from None
        if not result.is_finite() or result <= 0:
            raise ValueError(f"{label} must be greater than zero")
        return result

    async def config(self) -> dict[str, Any]:
        cache_key = self.cache.key("stars", "config")
        cached = await self.cache.get_json(cache_key)
        if cached is not None:
            return cached
        rows = await self.db.fetch(
            "SELECT key, value FROM settings WHERE key = ANY($1::text[])",
            list(self.KEYS),
        )
        values = {row["key"]: self._decode(row["value"]) for row in rows}
        rounding_mode = str(values.get("telegram_stars.rounding_mode", "ceil")).strip().casefold()
        if rounding_mode not in {"ceil", "round", "floor"}:
            rounding_mode = "ceil"
        try:
            per_usd = self._positive_decimal(values.get("telegram_stars.per_usd", 200), "Stars per USD").quantize(
                Decimal("0.0001")
            )
        except ValueError:
            per_usd = Decimal("200")
        try:
            minimum = max(1, int(values.get("telegram_stars.min_amount", 1)))
        except (TypeError, ValueError):
            minimum = 1
        result = {
            "enabled": self._as_bool(values.get("telegram_stars.enabled", False)),
            "per_usd": str(per_usd),
            "rounding_mode": rounding_mode,
            "min_amount": minimum,
            "instruction_text": str(
                values.get("telegram_stars.instruction_text") or self.DEFAULT_INSTRUCTION
            ).strip(),
            "currency": "XTR",
        }
        await self.cache.set_json(cache_key, result, ttl=300)
        return result

    async def enabled(self) -> bool:
        return bool((await self.config())["enabled"])

    @staticmethod
    def calculate_amount(price_usd: Decimal, config: dict[str, Any]) -> int:
        price = Decimal(str(price_usd))
        if not price.is_finite() or price <= 0:
            raise ValueError("Stars payment requires a positive product price")
        rate = StarsPaymentService._positive_decimal(config.get("per_usd", 200), "Stars per USD")
        rounding_mode = str(config.get("rounding_mode") or "ceil").casefold()
        rounding = {
            "ceil": ROUND_CEILING,
            "round": ROUND_HALF_UP,
            "floor": ROUND_FLOOR,
        }.get(rounding_mode, ROUND_CEILING)
        calculated = int((price * rate).to_integral_value(rounding=rounding))
        return max(1, int(config.get("min_amount") or 1), calculated)

    async def update_config(
        self,
        *,
        enabled: bool,
        per_usd: Decimal,
        rounding_mode: str,
        min_amount: int,
        instruction_text: str,
    ) -> dict[str, Any]:
        rate = self._positive_decimal(per_usd, "Stars per USD").quantize(Decimal("0.0001"))
        rounding = rounding_mode.strip().casefold()
        if rounding not in {"ceil", "round", "floor"}:
            raise ValueError("Invalid Stars rounding mode")
        minimum = max(1, int(min_amount))
        instruction = instruction_text.strip() or self.DEFAULT_INSTRUCTION
        values = {
            "telegram_stars.enabled": bool(enabled),
            "telegram_stars.per_usd": str(rate),
            "telegram_stars.rounding_mode": rounding,
            "telegram_stars.min_amount": minimum,
            "telegram_stars.instruction_text": instruction,
        }
        async with self.db.transaction() as conn:
            await conn.executemany(
                """
                INSERT INTO settings (key, value, description)
                VALUES ($1, $2::jsonb, $3)
                ON CONFLICT (key) DO UPDATE
                SET value = EXCLUDED.value,
                    description = EXCLUDED.description,
                    updated_at = now()
                """,
                [
                    (key, json.dumps(value), "Telegram Stars Pay setting")
                    for key, value in values.items()
                ],
            )
        await self.cache.delete(self.cache.key("stars", "config"))
        return await self.config()
