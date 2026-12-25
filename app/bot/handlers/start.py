from __future__ import annotations

import html

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from app.bot.callbacks import MenuCallback
from app.bot.keyboards import main_menu, payment_session_cancelled_keyboard
from app.bot.messages import payment_session_cancelled_text
from app.bot.session_cleanup import cancel_unfinished_payment_session_if_any
from app.bot.telegram import fast_callback_edit, safe_edit_or_answer
from app.bot.verification import send_verification_required
from app.services.container import ServiceContainer

router = Router(name="start")
DIVIDER = "━━━━━━━━━━━━━━━━━━━━"


async def _edit_or_answer(message: Message, text: str, *, reply_markup=None) -> None:
    await safe_edit_or_answer(message, text, reply_markup=reply_markup)


DEFAULT_WELCOME_TEXT = (
    "<b>🏪 — ASTRO SHOP — 🏪</b>\n"
    "━━━━━━━━━━━━━━━━━━━━\n\n"
    "👋 <b>Welcome, {username}!</b>\n\n"
    "<b>⭐ — SHOP FEATURES — ⭐</b>\n\n"
    "├ 🔑 <b>Premium Digital Products</b>\n"
    "├ ⚡ <b>Instant Delivery 24/7</b>\n"
    "├ 🔒 <b>Secure Payment</b>\n"
    "├ 💸 <b>Best Prices</b>\n"
    "├ 🎁 <b>Referral Rewards</b>\n"
    "└ 🎧 <b>Professional Support</b>\n\n"
    "━━━━━━━━━━━━━━━━━━━━\n\n"
    "🛍 <b>Click Shop Now to Start!</b>"
)


async def _dashboard_text(message: Message, db_user: dict, services: ServiceContainer) -> str:
    username = db_user.get("username") or (message.from_user.first_name if message.from_user else "Customer")
    template = await services.app_settings.get("store.welcome_text", DEFAULT_WELCOME_TEXT)
    if not isinstance(template, str):
        template = DEFAULT_WELCOME_TEXT
    return template.replace("{username}", html.escape(str(username)))


async def _main_menu_for_user(db_user: dict, services: ServiceContainer):
    keys = ("shop", "orders", "profile", "balance", "referral", "spin", "support", "about", "reseller")
    labels = {}
    for key in keys:
        value = await services.app_settings.get(f"bot.button.{key}", None)
        if isinstance(value, str) and value.strip():
            labels[key] = value.strip()
    return main_menu(
        show_reseller=await services.resellers.should_show_reseller_button(db_user["id"]),
        labels=labels,
    )


@router.message(CommandStart())
async def command_start(message: Message, state: FSMContext, db_user: dict, services: ServiceContainer) -> None:
    await state.clear()
    await message.answer(
        await _dashboard_text(message, db_user, services),
        reply_markup=await _main_menu_for_user(db_user, services),
    )


@router.message(Command("menu"))
async def command_menu(message: Message, state: FSMContext, db_user: dict, services: ServiceContainer) -> None:
    await state.clear()
    await message.answer(
        await _dashboard_text(message, db_user, services),
        reply_markup=await _main_menu_for_user(db_user, services),
    )


@router.message(Command("cancel"))
async def command_cancel(message: Message, state: FSMContext, db_user: dict, services: ServiceContainer) -> None:
    result = await cancel_unfinished_payment_session_if_any(
        state,
        db_user,
        services,
        trigger="/cancel",
    )
    if result == "cancelled":
        await message.answer(
            payment_session_cancelled_text(),
            reply_markup=payment_session_cancelled_keyboard(),
        )
        is_admin = bool(message.from_user and message.from_user.id in services.settings.admin_ids)
        if services.settings.phone_verification_required and not is_admin and not db_user.get("phone_verified"):
            await send_verification_required(message)
        return
    await state.clear()
    is_admin = bool(message.from_user and message.from_user.id in services.settings.admin_ids)
    if services.settings.phone_verification_required and not is_admin and not db_user.get("phone_verified"):
        await send_verification_required(message)
        return
    await message.answer(
        await _dashboard_text(message, db_user, services),
        reply_markup=await _main_menu_for_user(db_user, services),
    )


@router.callback_query(MenuCallback.filter(F.action == "home"))
async def menu_home(callback: CallbackQuery, db_user: dict, services: ServiceContainer) -> None:
    await callback.answer()
    await fast_callback_edit(
        callback,
        await _dashboard_text(callback.message, db_user, services),
        reply_markup=await _main_menu_for_user(db_user, services),
    )


@router.callback_query(MenuCallback.filter(F.action == "withdraw"))
async def menu_contact_support(callback: CallbackQuery) -> None:
    await callback.answer("Please contact support for this option.", show_alert=True)
