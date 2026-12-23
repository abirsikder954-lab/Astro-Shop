from __future__ import annotations

import asyncio
import html
import logging

from aiogram import F, Router
from aiogram.types import CallbackQuery, Message

from app.bot.callbacks import MenuCallback, SpinRewardCallback
from app.bot.keyboards import spin_keyboard
from app.bot.telegram import safe_edit_or_answer
from app.core.perf import run_background
from app.services.container import ServiceContainer

router = Router(name="spin")
DIVIDER = "━━━━━━━━━━━━━━━━━━━━"
SPIN_COOLDOWN_SECONDS = 86400
logger = logging.getLogger(__name__)


async def _edit_or_answer(message: Message, text: str, *, reply_markup=None) -> None:
    await safe_edit_or_answer(message, text, reply_markup=reply_markup)


def _format_remaining(seconds: int) -> str:
    seconds = max(0, int(seconds))
    hours, remainder = divmod(seconds, 3600)
    minutes = (remainder + 59) // 60
    if hours and minutes:
        return f"{hours}h {minutes}m"
    if hours:
        return f"{hours}h"
    return f"{max(1, minutes)}m"


def _datetime_label(value: object) -> str:
    if isinstance(value, str):
        return value[:16] if value else "Unknown"
    if value:
        return value.strftime("%Y-%m-%d %H:%M")
    return "Unknown"


async def _spin_remaining_seconds(services: ServiceContainer, user_id: int) -> int:
    cache_key = services.cache.key("spin", "cooldown", user_id)
    cached = await services.cache.get_json(cache_key)
    if cached is not None:
        return int(cached or 0)
    value = await services.db.fetchval(
        """
        SELECT GREATEST(0, $2::int - EXTRACT(EPOCH FROM (now() - created_at))::int)
        FROM spin_logs
        WHERE user_id = $1
        ORDER BY created_at DESC
        LIMIT 1
        """,
        user_id,
        SPIN_COOLDOWN_SECONDS,
    )
    remaining = int(value or 0)
    if remaining > 0:
        await services.cache.set_json(cache_key, remaining, ttl=min(120, remaining))
    return remaining


def _cooldown_text(remaining: int) -> str:
    return (
        "<b>⏳ SPIN COOLDOWN</b>\n"
        f"{DIVIDER}\n\n"
        "You already used your free spin today.\n\n"
        "🕒 <b>Next spin available in:</b>\n"
        f"{_format_remaining(remaining)}\n\n"
        "Come back later to try again."
    )


async def _spin_page_text(services: ServiceContainer, user_id: int) -> tuple[str, bool]:
    remaining = await _spin_remaining_seconds(services, user_id)
    if remaining > 0:
        return _cooldown_text(remaining), False
    return (
        "<b>🎰 LUCKY SPIN</b>\n"
        f"{DIVIDER}\n\n"
        "Try your luck and win exclusive rewards from ASTRO SHOP.\n\n"
        "🎁 <b>Possible Rewards:</b>\n"
        "├ 💰 Balance Bonus\n"
        "├ 🎟 Discount Coupon\n"
        "├ 🔑 Free License Key\n"
        "└ ⭐ Special Reward\n\n"
        f"{DIVIDER}\n\n"
        "🕒 <b>Cooldown:</b>\n"
        "One free spin every 24 hours.",
        True,
    )


async def _send_spin_page(message: Message, services: ServiceContainer, db_user: dict, *, edit: bool = False) -> None:
    text, can_spin = await _spin_page_text(services, db_user["id"])
    if edit:
        await _edit_or_answer(message, text, reply_markup=spin_keyboard(can_spin))
    else:
        await message.answer(text, reply_markup=spin_keyboard(can_spin))


async def _render_spin_result(message: Message, services: ServiceContainer, user_id: int, reward: dict) -> None:
    for frame in ["✨ Checking your luck...", "🎁 Preparing your reward..."]:
        await asyncio.sleep(0.35)
        await _edit_or_answer(message, f"<b>{frame}</b>")
    awarded = reward.get("awarded", {})
    reward_type = reward["reward_type"]
    if reward_type == "none":
        text = (
            "<b>😔 BETTER LUCK NEXT TIME</b>\n"
            f"{DIVIDER}\n\n"
            "No reward this time.\n\n"
            "Come back tomorrow and try again."
        )
    else:
        value = awarded.get("amount") or awarded.get("coupon_code") or reward.get("reward_value") or "-"
        text = (
            "<b>🎉 CONGRATULATIONS!</b>\n"
            f"{DIVIDER}\n\n"
            "You won:\n\n"
            f"🎁 <b>Reward:</b> <b>{html.escape(reward['name'])}</b>\n"
            f"💰 <b>Value:</b> <b>{html.escape(str(value))}</b>\n\n"
            "✅ <b>Reward has been added to your account.</b>"
        )
    await services.cache.set_json(services.cache.key("spin", "cooldown", user_id), SPIN_COOLDOWN_SECONDS, ttl=120)
    await _edit_or_answer(message, text, reply_markup=spin_keyboard(False))


@router.message(F.text.in_({"🎰 Lucky Spin", "🎡 Free Spin", "🎡 Lucky Spin"}))
async def free_spin(message: Message, db_user: dict, services: ServiceContainer) -> None:
    await _send_spin_page(message, services, db_user)


@router.callback_query(MenuCallback.filter(F.action == "spin"))
async def free_spin_callback(callback: CallbackQuery, db_user: dict, services: ServiceContainer) -> None:
    await callback.answer()
    await _send_spin_page(callback.message, services, db_user, edit=True)


@router.callback_query(SpinRewardCallback.filter())
async def spin_callback(callback: CallbackQuery, callback_data: SpinRewardCallback, db_user: dict, services: ServiceContainer) -> None:
    if callback_data.action == "history":
        await callback.answer()
        rows = await services.spin.history(db_user["id"])
        if not rows:
            await _edit_or_answer(callback.message, "📜 No spin history yet.", reply_markup=spin_keyboard(False))
        else:
            lines = [
                f"• {_datetime_label(item.get('created_at'))} - {html.escape(item['reward_name'])} ({item['reward_type']})"
                for item in rows
            ]
            await _edit_or_answer(callback.message, "<b>📜 Spin History</b>\n\n" + "\n".join(lines), reply_markup=spin_keyboard(False))
        return
    if callback_data.action != "spin":
        await callback.answer()
        return
    await callback.answer("Spinning...")
    remaining = await _spin_remaining_seconds(services, db_user["id"])
    if remaining > 0:
        await _edit_or_answer(callback.message, _cooldown_text(remaining), reply_markup=spin_keyboard(False))
        return
    await _edit_or_answer(callback.message, "<b>🎰 Spinning...</b>")
    try:
        reward = await services.spin.spin(db_user["id"])
    except ValueError as exc:
        remaining = await _spin_remaining_seconds(services, db_user["id"])
        if remaining > 0:
            await _edit_or_answer(callback.message, _cooldown_text(remaining), reply_markup=spin_keyboard(False))
        else:
            await _edit_or_answer(
                callback.message,
                f"<b>❌ Lucky Spin Unavailable</b>\n{DIVIDER}\n\n{html.escape(str(exc))}",
                reply_markup=spin_keyboard(False),
            )
        return
    asyncio.create_task(
        run_background(
            _render_spin_result(callback.message, services, db_user["id"], reward),
            logger,
            "lucky_spin_result",
        )
    )
