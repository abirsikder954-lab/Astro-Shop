from __future__ import annotations

from aiogram.types import KeyboardButton, Message, ReplyKeyboardMarkup


VERIFICATION_REQUIRED_TEXT = (
    "🔐 <b>VERIFICATION REQUIRED</b>\n"
    "━━━━━━━━━━━━━━━━━━━━\n\n"
    "To use ASTRO SHOP, please verify your phone number.\n\n"
    "<b>Why we need this:</b>\n"
    "• Secure your purchases\n"
    "• Deliver keys safely\n"
    "• Protect your account\n"
    "• Prevent fake/spam users\n\n"
    "Tap the button below to verify."
)


def phone_verification_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="📱 Share Phone Number", request_contact=True)]],
        resize_keyboard=True,
        one_time_keyboard=True,
        input_field_placeholder="Tap to verify your phone number",
    )


async def send_verification_required(message: Message) -> None:
    await message.answer(
        VERIFICATION_REQUIRED_TEXT,
        reply_markup=phone_verification_keyboard(),
    )
