from __future__ import annotations

import asyncio
import html
import logging
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.bot.messages import duration_label
from app.core.config import Settings
from app.core.perf import run_background

logger = logging.getLogger(__name__)


def _notification_time(value: Any, timezone: str) -> str:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return value
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            try:
                value = value.astimezone(ZoneInfo(timezone))
            except ZoneInfoNotFoundError:
                logger.warning("STOCK_OUT_TIMEZONE_UNAVAILABLE timezone=%s", timezone)
        return value.strftime("%Y-%m-%d %H:%M")
    return "N/A"


def stock_out_admin_text(event: dict[str, Any], timezone: str) -> str:
    variant = event.get("variant_name")
    if not variant and event.get("duration_days"):
        variant = duration_label(event["duration_days"])
    buyer_id = event.get("buyer_telegram_id") or "N/A"
    username = str(event.get("buyer_username") or "").strip().lstrip("@")
    buyer = f"@{html.escape(username)} / <code>{buyer_id}</code>" if username else f"<code>{buyer_id}</code>"
    return (
        "<b>⚠️ Product Stock Out!</b>\n\n"
        f"📦 <b>Product:</b> {html.escape(str(event.get('product_name') or 'Unknown'))}\n"
        f"⏱️ <b>Variant:</b> {html.escape(str(variant or 'N/A'))}\n"
        "📊 <b>Available Stock:</b> 0\n"
        f"🧾 <b>Last Order ID:</b> #{int(event['last_order_id'])}\n"
        f"👤 <b>Buyer:</b> {buyer}\n"
        f"🕒 <b>Time:</b> {_notification_time(event.get('notified_at'), timezone)}\n\n"
        "Please add new stock from admin panel."
    )


async def _send_stock_out_admin_notifications(bot: Any, settings: Settings, event: dict[str, Any]) -> None:
    text = stock_out_admin_text(event, settings.timezone)

    async def send_one(admin_id: int) -> None:
        try:
            await bot.send_message(admin_id, text)
        except Exception as exc:
            logger.warning(
                "STOCK_OUT_ADMIN_NOTIFY_FAILED admin_id=%s product_id=%s order_id=%s error=%s",
                admin_id,
                event.get("product_id"),
                event.get("last_order_id"),
                type(exc).__name__,
            )

    await asyncio.gather(*(send_one(admin_id) for admin_id in settings.admin_ids))


def schedule_stock_out_admin_notification(bot: Any, settings: Settings, event: dict[str, Any] | None) -> None:
    if not event or not settings.admin_ids:
        return
    asyncio.create_task(
        run_background(
            _send_stock_out_admin_notifications(bot, settings, event),
            logger,
            "stock_out_admin_notify",
        )
    )
