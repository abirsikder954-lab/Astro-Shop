from __future__ import annotations

import asyncio
import html
import logging
from typing import Any

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, LabeledPrice, Message, PreCheckoutQuery

from app.bot.callbacks import StarsCallback
from app.bot.keyboards import (
    purchase_success_keyboard,
    reseller_purchase_success_keyboard,
    stars_balance_cancelled_keyboard,
    stars_balance_invoice_cancel_keyboard,
    stars_cancelled_keyboard,
)
from app.bot.messages import money, reseller_order_success_text, telegram_stars_success_text
from app.bot.states import DepositStates
from app.bot.stock_alerts import schedule_stock_out_admin_notification
from app.bot.stars_cleanup import cleanup_stars_messages
from app.bot.telegram import safe_edit_or_answer
from app.core.perf import run_background
from app.services.container import ServiceContainer

router = Router(name="telegram_stars")
logger = logging.getLogger(__name__)


async def _expire_reservation(order_id: int, services: ServiceContainer) -> None:
    await asyncio.sleep(610)
    await services.orders.expire_stars_order(order_id)


async def _expire_balance_invoice(topup_id: int, services: ServiceContainer) -> None:
    await asyncio.sleep(910)
    await services.deposits.expire_stars_balance(topup_id)


async def _notify_referral(bot: Any, reward: dict[str, Any] | None) -> None:
    if not reward:
        return
    await bot.send_message(
        reward["telegram_id"],
        "🎁 <b>Referral Reward Added</b>\n\n"
        f"💰 <b>Reward:</b> ${reward['bonus']}\n"
        "Your referral reward has been added to your balance.",
    )


async def _notify_refund_failure(message: Message, services: ServiceContainer, order: dict[str, Any]) -> None:
    text = (
        "<b>⚠️ Telegram Stars delivery requires review</b>\n\n"
        f"🧾 <b>Order:</b> #{order['id']}\n"
        f"👤 <b>User:</b> <code>{message.from_user.id}</code>\n"
        f"⭐ <b>Stars:</b> {order.get('stars_amount') or 0}\n\n"
        "The Stars payment was received, but automatic delivery/refund did not complete."
    )
    for admin_id in services.settings.admin_ids:
        try:
            await message.bot.send_message(admin_id, text)
        except Exception as exc:
            logger.warning(
                "STARS_ADMIN_REVIEW_NOTIFY_FAILED order_id=%s admin_id=%s error=%s",
                order.get("id"),
                admin_id,
                type(exc).__name__,
            )


def _schedule_message_cleanup(
    bot: Any,
    chat_id: int,
    order: dict[str, Any],
    *,
    exclude_message_ids: set[int] | None = None,
) -> None:
    asyncio.create_task(
        run_background(
            cleanup_stars_messages(
                bot,
                chat_id,
                order,
                exclude_message_ids=exclude_message_ids,
            ),
            logger,
            f"stars_message_cleanup:{order.get('id')}",
        )
    )


async def _start_balance_stars(
    callback: CallbackQuery,
    state: FSMContext,
    db_user: dict[str, Any],
    services: ServiceContainer,
) -> None:
    data = await state.get_data()
    current_state = await state.get_state()
    amount = data.get("amount")
    if current_state != DepositStates.method.state or not amount:
        await state.clear()
        if callback.message:
            await safe_edit_or_answer(
                callback.message,
                "<b>⚠️ Session expired.</b>\nPlease start Add Balance again.",
                reply_markup=stars_balance_cancelled_keyboard(),
            )
        return
    try:
        topup = await services.deposits.create_pending_stars_balance(db_user["id"], amount)
    except ValueError as exc:
        text = (
            "Telegram Stars Pay is currently disabled."
            if str(exc) == "STARS_DISABLED"
            else str(exc)
        )
        if callback.message:
            await safe_edit_or_answer(
                callback.message,
                f"<b>❌ Stars invoice unavailable.</b>\n\n{html.escape(text)}",
                reply_markup=stars_balance_cancelled_keyboard(),
            )
        await state.clear()
        return

    instruction_text = str(topup.get("stars_instruction_text") or "").strip()
    if instruction_text == services.stars.DEFAULT_INSTRUCTION:
        instruction_text = (
            "Tap the invoice button below and complete the payment using Telegram Stars. "
            "After successful payment, your balance will be added automatically."
        )
    instruction = html.escape(instruction_text)
    text = (
        "<b>⭐ Telegram Stars Pay — Add Balance</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n\n"
        "You are going to add balance using Telegram Stars.\n\n"
        f"💰 <b>Balance Amount:</b> ${money(topup['amount'])}\n"
        f"⭐ <b>Stars Required:</b> {int(topup['stars_amount'])}\n"
        f"🧾 <b>Deposit ID:</b> <code>{html.escape(str(topup['reference_code']))}</code>\n\n"
        f"{instruction}"
    )
    instruction_message_id = int(callback.message.message_id) if callback.message else None
    if topup.get("superseded_messages"):
        asyncio.create_task(
            run_background(
                cleanup_stars_messages(
                    callback.bot,
                    callback.from_user.id,
                    topup["superseded_messages"],
                    exclude_message_ids={instruction_message_id} if instruction_message_id else None,
                ),
                logger,
                f"stars_balance_superseded_cleanup:{topup['id']}",
            )
        )

    invoice_message = None
    try:
        edit_task = asyncio.create_task(
            safe_edit_or_answer(callback.message, text, reply_markup=None)
            if callback.message
            else asyncio.sleep(0)
        )
        invoice_task = asyncio.create_task(
            callback.bot.send_invoice(
                chat_id=callback.from_user.id,
                title="ASTRO SHOP — Add Balance",
                description=f"Add ${money(topup['amount'])} balance to your ASTRO SHOP account",
                payload=str(topup["stars_invoice_payload"]),
                provider_token="",
                currency="XTR",
                prices=[LabeledPrice(label="ASTRO SHOP Balance", amount=int(topup["stars_amount"]))],
                start_parameter=f"stars_balance_{topup['id']}",
                reply_markup=stars_balance_invoice_cancel_keyboard(
                    int(topup["id"]),
                    int(topup["stars_amount"]),
                ),
            )
        )
        edit_result, invoice_result = await asyncio.gather(edit_task, invoice_task, return_exceptions=True)
        if isinstance(edit_result, BaseException):
            logger.warning("STARS_BALANCE_INSTRUCTION_EDIT_FAILED topup_id=%s", topup["id"])
        if isinstance(invoice_result, BaseException):
            raise invoice_result
        invoice_message = invoice_result
        try:
            await services.deposits.save_stars_balance_message_ids(
                int(topup["id"]),
                int(db_user["id"]),
                instruction_message_id=instruction_message_id,
                invoice_message_id=int(invoice_message.message_id),
                cancel_message_id=None,
            )
        except Exception as exc:
            logger.warning(
                "STARS_BALANCE_MESSAGE_IDS_SAVE_FAILED topup_id=%s error=%s",
                topup["id"],
                type(exc).__name__,
            )
    except Exception:
        logger.exception("STARS_BALANCE_INVOICE_SEND_FAILED topup_id=%s", topup["id"])
        await services.deposits.cancel_pending_stars_balance(
            int(topup["id"]),
            int(db_user["id"]),
            "Telegram Stars add balance invoice creation failed",
        )
        if invoice_message is not None:
            _schedule_message_cleanup(
                callback.bot,
                callback.from_user.id,
                {"invoice": invoice_message.message_id, "id": topup["id"]},
            )
        if callback.message:
            await safe_edit_or_answer(
                callback.message,
                "<b>❌ Telegram Stars invoice unavailable.</b>\n\nPlease try again later.",
                reply_markup=stars_balance_cancelled_keyboard(),
            )
        await state.clear()
        return
    await state.clear()
    asyncio.create_task(
        run_background(
            _expire_balance_invoice(int(topup["id"]), services),
            logger,
            f"stars_balance_invoice_expiry:{topup['id']}",
        )
    )


@router.callback_query(StarsCallback.filter())
async def telegram_stars_callback(
    callback: CallbackQuery,
    callback_data: StarsCallback,
    state: FSMContext,
    db_user: dict,
    services: ServiceContainer,
) -> None:
    if callback_data.action not in {"balance", "cancel", "cancel_balance"}:
        await callback.answer("Unknown Stars action.", show_alert=True)
        return
    await callback.answer()
    if callback_data.action == "balance":
        await _start_balance_stars(callback, state, db_user, services)
        return
    if callback_data.action == "cancel_balance":
        try:
            topup = await services.deposits.cancel_pending_stars_balance(callback_data.id, db_user["id"])
        except ValueError:
            if callback.message:
                await safe_edit_or_answer(
                    callback.message,
                    "<b>⚠️ Stars payment request not found.</b>",
                    reply_markup=stars_balance_cancelled_keyboard(),
                )
            return
        if topup.get("already_paid"):
            if callback.message:
                await safe_edit_or_answer(
                    callback.message,
                    "<b>✅ This payment is already completed.</b>",
                    reply_markup=stars_balance_cancelled_keyboard(),
                )
            return
        await state.clear()
        current_message_id = int(callback.message.message_id) if callback.message else None
        legacy_helper = bool(
            current_message_id is not None
            and topup.get("stars_cancel_message_id")
            and int(topup["stars_cancel_message_id"]) == current_message_id
        )
        _schedule_message_cleanup(
            callback.bot,
            callback.from_user.id,
            topup,
            exclude_message_ids={current_message_id} if legacy_helper else None,
        )
        cancel_text = (
            "<b>❌ Stars Payment Cancelled</b>\n\n"
            "Your Telegram Stars Add Balance request has been cancelled.\n"
            "You can choose another payment method or start again."
        )
        if callback.message and legacy_helper:
            await safe_edit_or_answer(
                callback.message,
                cancel_text,
                reply_markup=stars_balance_cancelled_keyboard(),
            )
        else:
            await callback.bot.send_message(
                callback.from_user.id,
                cancel_text,
                reply_markup=stars_balance_cancelled_keyboard(),
            )
        return
    try:
        order = await services.orders.cancel_pending_stars_order(callback_data.id, db_user["id"])
    except ValueError:
        await callback.answer("Stars payment request not found.", show_alert=True)
        return
    if order.get("already_paid"):
        if callback.message:
            await safe_edit_or_answer(
                callback.message,
                "<b>✅ This payment is already completed.</b>",
                reply_markup=stars_cancelled_keyboard(
                    int(order["product_id"]),
                    reseller=order.get("order_source") == "reseller",
                ),
            )
        return

    await state.clear()
    current_message_id = int(callback.message.message_id) if callback.message else None
    legacy_helper = bool(
        current_message_id is not None
        and order.get("stars_cancel_message_id")
        and int(order["stars_cancel_message_id"]) == current_message_id
    )
    _schedule_message_cleanup(
        callback.bot,
        callback.from_user.id,
        order,
        exclude_message_ids={current_message_id} if legacy_helper else None,
    )
    text = (
        "<b>❌ Stars Payment Cancelled</b>\n\n"
        "Your Telegram Stars payment request has been cancelled.\n"
        "You can choose another payment method or start again."
    )
    if callback.message and legacy_helper:
        await safe_edit_or_answer(
            callback.message,
            text,
            reply_markup=stars_cancelled_keyboard(
                int(order["product_id"]),
                reseller=order.get("order_source") == "reseller",
            ),
        )
    else:
        await callback.bot.send_message(
            callback.from_user.id,
            text,
            reply_markup=stars_cancelled_keyboard(
                int(order["product_id"]),
                reseller=order.get("order_source") == "reseller",
            ),
        )


@router.pre_checkout_query()
async def telegram_stars_pre_checkout(
    query: PreCheckoutQuery,
    services: ServiceContainer,
) -> None:
    if query.invoice_payload.startswith("stars_bal_"):
        try:
            await services.deposits.validate_stars_balance_checkout(
                payload=query.invoice_payload,
                telegram_id=query.from_user.id,
                currency=query.currency,
                total_amount=query.total_amount,
            )
        except ValueError as exc:
            logger.warning(
                "STARS_BALANCE_PRECHECKOUT_REJECTED user_id=%s payload=%s reason=%s",
                query.from_user.id,
                query.invoice_payload[:28],
                exc,
            )
            await query.answer(ok=False, error_message="This Add Balance invoice is no longer payable. Please start again.")
            return
        except Exception:
            logger.exception("STARS_BALANCE_PRECHECKOUT_ERROR user_id=%s", query.from_user.id)
            await query.answer(ok=False, error_message="Payment validation is temporarily unavailable. Please try again.")
            return
        await query.answer(ok=True)
        return
    try:
        order = await services.orders.reserve_stars_order(
            payload=query.invoice_payload,
            telegram_id=query.from_user.id,
            currency=query.currency,
            total_amount=query.total_amount,
        )
    except ValueError as exc:
        logger.warning(
            "STARS_PRECHECKOUT_REJECTED user_id=%s payload=%s reason=%s",
            query.from_user.id,
            query.invoice_payload[:24],
            exc,
        )
        await query.answer(ok=False, error_message="This Stars invoice is no longer payable. Please start again.")
        return
    except Exception:
        logger.exception("STARS_PRECHECKOUT_ERROR user_id=%s", query.from_user.id)
        await query.answer(ok=False, error_message="Payment validation is temporarily unavailable. Please try again.")
        return

    await query.answer(ok=True)
    asyncio.create_task(
        run_background(
            _expire_reservation(int(order["id"]), services),
            logger,
            f"stars_reservation_expiry:{order['id']}",
        )
    )


@router.message(F.successful_payment)
async def telegram_stars_successful_payment(
    message: Message,
    services: ServiceContainer,
) -> None:
    payment = message.successful_payment
    if payment is None:
        return
    charge_id = str(payment.telegram_payment_charge_id or "").strip()
    if payment.currency != "XTR" or not charge_id:
        logger.error(
            "STARS_PAYMENT_INVALID user_id=%s currency=%s has_charge=%s",
            message.from_user.id,
            payment.currency,
            bool(charge_id),
        )
        return

    if payment.invoice_payload.startswith("stars_bal_"):
        try:
            topup = await services.deposits.complete_stars_balance(
                payload=payment.invoice_payload,
                telegram_id=message.from_user.id,
                currency=payment.currency,
                total_amount=payment.total_amount,
                telegram_charge_id=charge_id,
                provider_charge_id=payment.provider_payment_charge_id,
            )
        except ValueError as exc:
            logger.warning(
                "STARS_BALANCE_PAYMENT_REJECTED user_id=%s charge_id=%s reason=%s",
                message.from_user.id,
                charge_id,
                exc,
            )
            try:
                refunded = await message.bot.refund_star_payment(
                    user_id=message.from_user.id,
                    telegram_payment_charge_id=charge_id,
                )
            except Exception:
                refunded = False
                logger.exception("STARS_BALANCE_REFUND_FAILED user_id=%s", message.from_user.id)
            if refunded:
                await services.deposits.record_rejected_stars_balance_refund(
                    payload=payment.invoice_payload,
                    telegram_id=message.from_user.id,
                    telegram_charge_id=charge_id,
                    provider_charge_id=payment.provider_payment_charge_id,
                )
            await message.answer(
                "<b>⚠️ Add Balance payment could not be completed.</b>\n\n"
                + (
                    "Your Telegram Stars were refunded automatically."
                    if refunded
                    else "Your payment is protected. Please contact support with this payment message."
                )
            )
            return
        except Exception:
            logger.exception("STARS_BALANCE_PROCESSING_ERROR user_id=%s", message.from_user.id)
            await message.answer(
                "<b>⚠️ Balance processing is temporarily unavailable.</b>\n\n"
                "Your payment is protected. Please contact support with this payment message."
            )
            return
        _schedule_message_cleanup(message.bot, message.from_user.id, topup)
        if topup.get("already_processed"):
            logger.info("STARS_BALANCE_ALREADY_PROCESSED topup_id=%s", topup["id"])
            return
        await message.answer(
            "<b>✅ Balance Added Successfully!</b>\n\n"
            f"💰 <b>Added:</b> ${money(topup['amount'])}\n"
            f"⭐ <b>Paid:</b> {int(topup['stars_amount'])} Stars\n"
            f"💳 <b>New Balance:</b> ${money(topup['new_balance'])}\n\n"
            "Thank you for choosing ASTRO SHOP.",
            reply_markup=stars_balance_cancelled_keyboard(),
        )
        if topup.get("referral_reward"):
            asyncio.create_task(
                run_background(
                    _notify_referral(message.bot, topup["referral_reward"]),
                    logger,
                    f"stars_balance_referral_notify:{topup['id']}",
                )
            )
        return

    try:
        order = await services.orders.complete_stars_order(
            payload=payment.invoice_payload,
            telegram_id=message.from_user.id,
            currency=payment.currency,
            total_amount=payment.total_amount,
            telegram_charge_id=charge_id,
            provider_charge_id=payment.provider_payment_charge_id,
        )
    except ValueError as exc:
        logger.warning(
            "STARS_PAYMENT_REJECTED user_id=%s charge_id=%s reason=%s",
            message.from_user.id,
            charge_id,
            exc,
        )
        try:
            refunded = await message.bot.refund_star_payment(
                user_id=message.from_user.id,
                telegram_payment_charge_id=charge_id,
            )
        except Exception:
            refunded = False
            logger.exception("STARS_INVALID_PAYMENT_REFUND_FAILED user_id=%s", message.from_user.id)
        refunded_order = None
        if refunded:
            try:
                refunded_order = await services.orders.record_rejected_stars_payment_refund(
                    payload=payment.invoice_payload,
                    telegram_id=message.from_user.id,
                    telegram_charge_id=charge_id,
                    provider_charge_id=payment.provider_payment_charge_id,
                )
            except Exception:
                logger.exception("STARS_REJECTED_PAYMENT_REFUND_RECORD_FAILED user_id=%s", message.from_user.id)
        if refunded_order:
            _schedule_message_cleanup(message.bot, message.from_user.id, refunded_order)
        await message.answer(
            "<b>⚠️ Payment could not be completed.</b>\n\n"
            + (
                "Your Telegram Stars were refunded automatically."
                if refunded
                else "Your payment is under admin review. Please contact support with this payment message."
            )
        )
        return
    except Exception:
        logger.exception("STARS_PAYMENT_PROCESSING_ERROR user_id=%s", message.from_user.id)
        await message.answer(
            "<b>⚠️ Payment processing is temporarily unavailable.</b>\n\n"
            "Your payment is protected. Please contact support with this payment message."
        )
        return

    if order.get("already_processed"):
        logger.info("STARS_PAYMENT_ALREADY_PROCESSED order_id=%s", order["id"])
        _schedule_message_cleanup(message.bot, message.from_user.id, order)
        return

    if order.get("requires_refund"):
        _schedule_message_cleanup(message.bot, message.from_user.id, order)
        try:
            refunded = await message.bot.refund_star_payment(
                user_id=message.from_user.id,
                telegram_payment_charge_id=charge_id,
            )
        except Exception:
            refunded = False
            logger.exception("STARS_STOCK_REFUND_FAILED order_id=%s", order["id"])
        if refunded:
            await services.orders.mark_stars_refunded(int(order["id"]), charge_id)
            await message.answer(
                "<b>⚠️ Product became unavailable.</b>\n\n"
                "Your Telegram Stars were refunded automatically. Please choose another product."
            )
        else:
            await message.answer(
                "<b>⚠️ Delivery is under review.</b>\n\n"
                "Your payment was received, but automatic delivery could not complete. Admin has been notified."
            )
            asyncio.create_task(
                run_background(
                    _notify_refund_failure(message, services, order),
                    logger,
                    f"stars_refund_review:{order['id']}",
                )
            )
        return

    if order.get("order_source") == "reseller":
        text = reseller_order_success_text(
            product_name=order["product_name"],
            duration_days=order.get("duration_days"),
            variant_name=order.get("variant_name"),
            quantity=int(order.get("quantity") or 1),
            delivered_payload=order.get("delivered_payload"),
        )
        keyboard = reseller_purchase_success_keyboard()
    else:
        text = telegram_stars_success_text(
            product_name=order["product_name"],
            duration_days=order.get("duration_days"),
            variant_name=order.get("variant_name"),
            quantity=int(order.get("quantity") or 1),
            delivered_payload=order.get("delivered_payload"),
        )
        keyboard = purchase_success_keyboard()
    await message.answer(text, reply_markup=keyboard)
    _schedule_message_cleanup(message.bot, message.from_user.id, order)
    schedule_stock_out_admin_notification(message.bot, services.settings, order.get("stock_out_event"))
    if order.get("referral_reward"):
        asyncio.create_task(
            run_background(
                _notify_referral(message.bot, order["referral_reward"]),
                logger,
                f"stars_referral_notify:{order['id']}",
            )
        )
