from __future__ import annotations

import asyncio
import logging
from decimal import Decimal
from typing import Any

from app.core.perf import run_background

logger = logging.getLogger(__name__)


def balance_adjustment_text(amount: Decimal, new_balance: Decimal, currency: str) -> str:
    absolute_amount = abs(amount).quantize(Decimal("0.01"))
    balance = Decimal(str(new_balance)).quantize(Decimal("0.01"))
    prefix = "$" if currency.upper() == "USD" else f"{currency.upper()} "
    if amount > 0:
        return (
            "<b>✅ Balance Added!</b>\n\n"
            f"💰 <b>Amount:</b> {prefix}{absolute_amount}\n"
            f"💳 <b>New Balance:</b> {prefix}{balance}\n\n"
            "Thank you for using ASTRO SHOP."
        )
    return (
        "<b>⚠️ Balance Deducted!</b>\n\n"
        f"💰 <b>Amount:</b> {prefix}{absolute_amount}\n"
        f"💳 <b>New Balance:</b> {prefix}{balance}\n\n"
        "If you have any questions, please contact support."
    )


async def _send_balance_adjustment_notification(
    bot: Any,
    telegram_id: int,
    amount: Decimal,
    new_balance: Decimal,
    currency: str,
) -> None:
    try:
        await bot.send_message(
            telegram_id,
            balance_adjustment_text(amount, new_balance, currency),
        )
    except Exception as exc:
        logger.warning(
            "ADMIN_BALANCE_NOTIFY_FAILED telegram_id=%s adjustment=%s error=%s",
            telegram_id,
            "add" if amount > 0 else "deduct",
            type(exc).__name__,
        )


def schedule_balance_adjustment_notification(
    bot: Any,
    user: dict[str, Any],
    amount: Decimal,
    currency: str,
) -> None:
    if not user.get("telegram_id") or amount == 0:
        return
    asyncio.create_task(
        run_background(
            _send_balance_adjustment_notification(
                bot,
                int(user["telegram_id"]),
                amount,
                Decimal(str(user["balance"])),
                currency,
            ),
            logger,
            "admin_balance_notify",
        )
    )
