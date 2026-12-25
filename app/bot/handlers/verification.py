from __future__ import annotations

import html
import logging
from typing import Any

from aiogram import F, Router
from aiogram.filters import BaseFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import Message, ReplyKeyboardRemove

from app.bot.verification import phone_verification_keyboard
from app.core.phone import mask_phone_number, normalize_phone_number, phone_country
from app.services.container import ServiceContainer

router = Router(name="phone_verification")
logger = logging.getLogger(__name__)


class UnverifiedContactFilter(BaseFilter):
    async def __call__(
        self,
        message: Message,
        **data: Any,
    ) -> bool | dict[str, Any]:
        services = data.get("services")
        settings = data.get("settings") or getattr(services, "settings", None)
        if settings is None or not bool(getattr(settings, "phone_verification_required", False)):
            return False
        if message.from_user and message.from_user.id in settings.admin_ids:
            return False
        db_user = data.get("db_user") or data.get("user")
        if not db_user and services is not None and message.from_user is not None:
            try:
                db_user = await services.users.get_by_telegram_id(message.from_user.id)
                if db_user is None:
                    db_user = await services.users.upsert_from_telegram(message.from_user)
            except Exception:
                logger.exception("PHONE_VERIFICATION_USER_LOOKUP_FAILED user_id=%s", message.from_user.id)
                return True
        if not db_user or bool(db_user.get("phone_verified")):
            return False
        return {"db_user": db_user}


@router.message(UnverifiedContactFilter(), F.contact)
async def verify_phone_contact(
    message: Message,
    state: FSMContext,
    services: ServiceContainer,
    db_user: dict | None = None,
) -> None:
    contact = message.contact
    sender = message.from_user
    contact_user_id = contact.user_id if contact else None
    # Native request_contact shares include the sender's Telegram user ID.
    # Reject ID-less/manual contacts so another person's number cannot verify the account.
    if contact is None or sender is None or contact_user_id != sender.id:
        await message.answer(
            "❌ <b>Verification Failed</b>\n\n"
            "Please share your own Telegram phone number using the button below.",
            reply_markup=phone_verification_keyboard(),
        )
        return

    phone_number = normalize_phone_number(contact.phone_number)
    if not phone_number:
        await message.answer(
            "❌ <b>Verification Failed</b>\n\n"
            "Telegram did not provide a valid phone number. Please try again using the button below.",
            reply_markup=phone_verification_keyboard(),
        )
        return

    if not db_user and sender is not None:
        try:
            db_user = await services.users.get_by_telegram_id(sender.id)
            if db_user is None:
                db_user = await services.users.upsert_from_telegram(sender)
        except Exception:
            logger.exception("PHONE_VERIFICATION_USER_LOOKUP_FAILED user_id=%s", sender.id)
    if not db_user:
        await message.answer(
            "❌ <b>Verification Temporarily Unavailable</b>\n\nPlease try again in a moment.",
            reply_markup=phone_verification_keyboard(),
        )
        return

    country = phone_country(phone_number)
    updated_user = await services.users.verify_phone(
        int(db_user["id"]),
        phone_number,
        country,
    )
    await state.clear()
    await message.answer(
        "✅ <b>Phone Verified!</b>\n\n"
        f"📱 <b>Number:</b> {html.escape(mask_phone_number(phone_number))}\n"
        f"🌍 <b>Country:</b> {html.escape(country)}\n\n"
        "Welcome to ASTRO SHOP.",
        reply_markup=ReplyKeyboardRemove(),
    )

    # Keep the established home card and inline menu unchanged after verification.
    from app.bot.handlers.start import _dashboard_text, _main_menu_for_user

    await message.answer(
        await _dashboard_text(message, updated_user, services),
        reply_markup=await _main_menu_for_user(updated_user, services),
    )
