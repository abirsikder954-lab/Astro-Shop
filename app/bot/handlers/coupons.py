from __future__ import annotations

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from app.bot.states import CouponStates
from app.services.container import ServiceContainer

router = Router(name="coupons")


@router.message(F.text.in_({"🎁 Redeem", "🎁 Redeem Code"}))
async def redeem_start(message: Message, state: FSMContext) -> None:
    await state.set_state(CouponStates.code)
    await message.answer(
        "<b>🎁 Redeem Code</b>\n\n"
        "Enter your redeem code below.\n\n"
        "💎 Rewards will be added automatically after successful validation."
    )


@router.message(CouponStates.code)
async def redeem_code(message: Message, state: FSMContext, db_user: dict, services: ServiceContainer) -> None:
    await state.clear()
    if not message.text:
        await message.answer("❌ Please send a valid redeem code.")
        return
    try:
        amount = await services.coupons.redeem_balance_coupon(db_user["id"], message.text)
    except ValueError as exc:
        await message.answer(f"❌ Redeem failed\n📌 Reason: {exc}")
        return
    await message.answer(
        "<b>✅ Redeem Successful</b>\n\n"
        f"💰 Amount Added: <b>{amount} {services.settings.currency}</b>"
    )
