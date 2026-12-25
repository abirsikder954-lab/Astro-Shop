from __future__ import annotations

import asyncio
import html
import logging
from decimal import Decimal, InvalidOperation

import asyncpg

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from app.bot.callbacks import (
    AdminDepositCallback,
    DepositActionCallback,
    DepositAmountCallback,
    DepositCopyCallback,
    DepositMethodCallback,
    MenuCallback,
)
from app.bot.keyboards import (
    admin_deposit_keyboard,
    back_to_menu_keyboard,
    deposit_amount_keyboard,
    deposit_instruction_keyboard,
    deposit_methods_keyboard,
    deposit_proof_keyboard,
    deposit_submitted_keyboard,
    duplicate_txid_same_user_keyboard,
    duplicate_txid_used_keyboard,
    payment_session_cancelled_keyboard,
    purchase_success_keyboard,
    reseller_purchase_success_keyboard,
)
from app.bot.messages import (
    PAYMENT_MESSAGE_DEFAULTS,
    duplicate_txid_text,
    money,
    payment_session_cancelled_text,
    payment_instruction_template,
    payment_method_emoji,
    payment_method_label,
    purchase_success_text,
    reseller_order_success_text,
    render_message_template,
    transaction_label,
    txid_prompt_text,
)
from app.bot.states import DepositStates
from app.bot.stock_alerts import schedule_stock_out_admin_notification
from app.bot.telegram import safe_edit_or_answer
from app.core.perf import run_background
from app.services.container import ServiceContainer
from app.services.deposits import DuplicateTransactionError

router = Router(name="deposits")
DIVIDER = "━━━━━━━━━━━━━━━━━━━━"
logger = logging.getLogger(__name__)


async def _edit_or_answer(message: Message, text: str, *, reply_markup=None) -> None:
    await safe_edit_or_answer(message, text, reply_markup=reply_markup)


def _money(value: object) -> Decimal:
    return Decimal(str(value or "0")).quantize(Decimal("0.01"))


async def _payment_message(services: ServiceContainer, key: str, **values: object) -> str:
    default = PAYMENT_MESSAGE_DEFAULTS[key]
    template = await services.app_settings.get(key, default)
    template = payment_instruction_template(key, template)
    return render_message_template(template, **values)


def _duplicate_txid_markup(flow: str, same_user: bool):
    return duplicate_txid_same_user_keyboard(flow) if same_user else duplicate_txid_used_keyboard(flow)


def _fallback_duplicate(method: str, transaction_id: str) -> dict:
    return {
        "id": 0,
        "user_id": 0,
        "method": method,
        "transaction_id": transaction_id,
        "status": "submitted",
        "purpose": "balance",
        "order_id": None,
        "amount": "0.00",
        "created_at": None,
    }


async def _show_duplicate_txid(
    message: Message,
    db_user: dict,
    existing: dict,
    *,
    transaction_id: str,
    method: str,
    flow: str,
) -> None:
    same_user = int(existing.get("user_id") or 0) == int(db_user["id"])
    existing_method = str(existing.get("method") or method)
    logger.warning(
        "PAYMENT_DUPLICATE_TXID user_id=%s method=%s txid=%s existing_topup_id=%s existing_user_id=%s status=%s purpose=%s flow=%s",
        db_user["id"],
        existing_method,
        transaction_id,
        existing.get("id"),
        existing.get("user_id"),
        existing.get("status"),
        existing.get("purpose"),
        flow,
    )
    await _edit_or_answer(
        message,
        duplicate_txid_text(
            transaction_id=transaction_id,
            method=existing_method,
            status=existing.get("status"),
            same_user=same_user,
        ),
        reply_markup=_duplicate_txid_markup(flow, same_user),
    )


async def _cancel_duplicate_pending_reference(
    services: ServiceContainer,
    db_user: dict,
    data: dict,
    existing: dict,
) -> None:
    topup_id = data.get("topup_id")
    if not topup_id:
        return
    try:
        if int(topup_id) == int(existing.get("id") or 0):
            return
    except (TypeError, ValueError):
        return
    await services.deposits.cancel_pending_payment_reference(int(topup_id), db_user["id"])


async def _show_duplicate_from_exception(
    target: Message,
    state: FSMContext,
    db_user: dict,
    services: ServiceContainer,
    data: dict,
    exc: BaseException,
) -> bool:
    if isinstance(exc, DuplicateTransactionError):
        existing = exc.existing
    elif isinstance(exc, asyncpg.exceptions.UniqueViolationError) and "topups_unique_pending_txid_idx" in str(exc):
        existing = await services.deposits.get_by_method_and_transaction_id(
            str(data.get("method_name") or ""),
            str(data.get("transaction_id") or ""),
        )
    else:
        return False
    if existing:
        await _cancel_duplicate_pending_reference(services, db_user, data, existing)
    await state.clear()
    await _show_duplicate_txid(
        target,
        db_user,
        existing or _fallback_duplicate(str(data.get("method_name") or ""), str(data.get("transaction_id") or "")),
        transaction_id=str(data.get("transaction_id") or ""),
        method=str(data.get("method_name") or ""),
        flow="add_balance",
    )
    return True


async def _screenshot_required(services: ServiceContainer) -> bool:
    value = await services.app_settings.get("bot.payment.screenshot_required", False)
    return str(value).lower() in {"1", "true", "yes", "on"}


async def _animate_payment_submission(message: Message, *, edit: bool = False) -> Message:
    frame = "✅ <b>Finalizing payment submission...</b>"
    if edit:
        try:
            await safe_edit_or_answer(message, frame)
        except Exception:
            pass
        return message
    return await message.answer(frame)


async def _show_add_balance_start(
    message: Message,
    state: FSMContext,
    db_user: dict,
    services: ServiceContainer,
    *,
    edit: bool = False,
) -> None:
    data = await state.get_data()
    await services.deposits.cancel_pending_payment_reference(data.get("topup_id"), db_user["id"])
    await state.clear()
    methods, stars_config = await asyncio.gather(
        services.payments.active(),
        services.stars.config(),
    )
    stars_enabled = bool(stars_config["enabled"])
    if not methods and not stars_enabled:
        text = "<b>❌ No payment methods are active right now.</b>\n\nPlease contact support."
        if edit:
            await _edit_or_answer(message, text, reply_markup=back_to_menu_keyboard())
        else:
            await message.answer(text, reply_markup=back_to_menu_keyboard())
        return
    text = (
        "<b>💰 ASTRO SHOP ADD BALANCE</b>\n"
        f"{DIVIDER}\n\n"
        f"💵 <b>Current Balance:</b> <b>{money(db_user['balance'])} {services.settings.currency}</b>\n\n"
        f"{DIVIDER}\n\n"
        "<b>💳 SELECT AMOUNT TO DEPOSIT:</b>\n"
        f"{DIVIDER}\n\n"
        "<b>⚡ Payment Methods:</b>\n"
        "├ 🇮🇳 UPI (India)\n"
        "├ 🇧🇩 bKash (Bangladesh)\n"
        "├ 🟡 Binance Pay (USDT)\n"
        "├ 🇮🇩 QRIS (IDR)\n"
        + ("└ ⭐ Telegram Stars Pay (Automatic)\n\n" if stars_enabled else "\n")
        + "✅ <b>Use balance for purchases!</b>"
    )
    if edit:
        await _edit_or_answer(message, text, reply_markup=deposit_amount_keyboard())
    else:
        await message.answer(text, reply_markup=deposit_amount_keyboard())


@router.message(F.text.in_({"💰 Add Balance", "💳 Deposit", "💰 Deposit"}))
async def deposit_start(message: Message, state: FSMContext, db_user: dict, services: ServiceContainer) -> None:
    await _show_add_balance_start(message, state, db_user, services)


@router.callback_query(MenuCallback.filter(F.action == "add_balance"))
async def deposit_menu_callback(callback: CallbackQuery, state: FSMContext, db_user: dict, services: ServiceContainer) -> None:
    await callback.answer()
    await _show_add_balance_start(callback.message, state, db_user, services, edit=True)


@router.callback_query(DepositActionCallback.filter(F.action == "start"))
async def deposit_start_callback(callback: CallbackQuery, state: FSMContext, db_user: dict, services: ServiceContainer) -> None:
    await callback.answer()
    await _show_add_balance_start(callback.message, state, db_user, services, edit=True)


@router.callback_query(DepositActionCallback.filter(F.action == "custom_amount"))
async def deposit_custom_amount(callback: CallbackQuery, state: FSMContext, services: ServiceContainer) -> None:
    await callback.answer()
    await state.set_state(DepositStates.amount)
    await _edit_or_answer(
        callback.message,
        "<b>✏️ Custom Amount</b>\n"
        f"{DIVIDER}\n\n"
        "<b>Please enter the amount you want to add.</b>",
        reply_markup=back_to_menu_keyboard(),
    )


@router.callback_query(DepositActionCallback.filter(F.action == "cancel"))
async def deposit_cancel(callback: CallbackQuery, state: FSMContext, db_user: dict, services: ServiceContainer) -> None:
    await callback.answer()
    data = await state.get_data()
    current_state = await state.get_state()
    payment_states = {
        DepositStates.confirm.state,
        DepositStates.txid.state,
        DepositStates.screenshot.state,
    }
    if not data.get("topup_id") or current_state not in payment_states:
        await state.clear()
        from app.bot.handlers.start import _dashboard_text, _main_menu_for_user

        await _edit_or_answer(
            callback.message,
            await _dashboard_text(callback.message, db_user, services),
            reply_markup=await _main_menu_for_user(db_user, services),
        )
        return
    await services.deposits.cancel_pending_payment_reference(data.get("topup_id"), db_user["id"])
    await state.clear()
    await _edit_or_answer(callback.message, payment_session_cancelled_text(), reply_markup=payment_session_cancelled_keyboard())


@router.callback_query(DepositActionCallback.filter(F.action == "back_amount"))
async def deposit_back_to_amounts(
    callback: CallbackQuery,
    state: FSMContext,
    db_user: dict,
    services: ServiceContainer,
) -> None:
    await callback.answer()
    await _show_add_balance_start(callback.message, state, db_user, services, edit=True)


@router.callback_query(DepositAmountCallback.filter())
async def deposit_amount_button(
    callback: CallbackQuery,
    callback_data: DepositAmountCallback,
    state: FSMContext,
    services: ServiceContainer,
) -> None:
    try:
        amount = Decimal(callback_data.amount).quantize(Decimal("0.01"))
    except InvalidOperation:
        await callback.answer("Invalid amount.", show_alert=True)
        return
    await callback.answer()
    await _show_deposit_methods(callback.message, state, amount, services, edit=True)


@router.message(DepositStates.amount)
async def deposit_amount(message: Message, state: FSMContext, services: ServiceContainer) -> None:
    try:
        amount = Decimal((message.text or "").strip()).quantize(Decimal("0.01"))
    except (InvalidOperation, AttributeError):
        await message.answer("❌ Please enter a valid amount, for example: <code>50</code>")
        return
    if amount <= 0:
        await message.answer("❌ Amount must be greater than zero.")
        return
    await _show_deposit_methods(message, state, amount, services)


async def _show_deposit_methods(
    message: Message,
    state: FSMContext,
    amount: Decimal,
    services: ServiceContainer,
    *,
    edit: bool = False,
) -> None:
    methods, stars_config = await asyncio.gather(
        services.payments.active(),
        services.stars.config(),
    )
    stars_enabled = bool(stars_config["enabled"])
    if not methods and not stars_enabled:
        await state.clear()
        text = "<b>❌ No payment methods are active right now.</b>\n\nPlease contact support."
        if edit:
            await _edit_or_answer(message, text, reply_markup=back_to_menu_keyboard())
        else:
            await message.answer(text, reply_markup=back_to_menu_keyboard())
        return
    await state.update_data(amount=str(amount))
    await state.set_state(DepositStates.method)
    text = (
        "<b>💳 SELECT PAYMENT METHOD</b>\n"
        f"{DIVIDER}\n\n"
        f"💰 <b>Amount:</b> <b>{amount} {services.settings.currency}</b>\n\n"
        "<b>Choose your payment method below.</b>"
    )
    if edit:
        await _edit_or_answer(
            message,
            text,
            reply_markup=deposit_methods_keyboard(methods, stars_enabled=stars_enabled),
        )
    else:
        await message.answer(
            text,
            reply_markup=deposit_methods_keyboard(methods, stars_enabled=stars_enabled),
        )


@router.callback_query(StateFilter(DepositStates.method), DepositMethodCallback.filter())
async def deposit_method(
    callback: CallbackQuery,
    callback_data: DepositMethodCallback,
    state: FSMContext,
    db_user: dict,
    services: ServiceContainer,
) -> None:
    await callback.answer()
    data = await state.get_data()
    amount = data.get("amount")
    current_state = await state.get_state()
    logger.debug(
        "deposit_method selected amount=%s method_id=%s state=%s user_id=%s",
        amount,
        callback_data.id,
        current_state,
        callback.from_user.id if callback.from_user else None,
    )
    if not amount:
        await state.clear()
        await _edit_or_answer(
            callback.message,
            "<b>⚠️ Session expired.</b>\nPlease start deposit again.",
            reply_markup=back_to_menu_keyboard(),
        )
        return
    method = await services.payments.get_active(callback_data.id)
    if not method:
        await _edit_or_answer(callback.message, "<b>❌ Payment method unavailable.</b>", reply_markup=back_to_menu_keyboard())
        return
    await _send_deposit_instructions(callback.message, state, db_user, method, Decimal(str(amount)), services, edit=True)


async def _send_deposit_instructions(
    message: Message,
    state: FSMContext,
    db_user: dict,
    method: dict,
    amount: Decimal,
    services: ServiceContainer,
    *,
    edit: bool = False,
) -> None:
    if amount <= 0:
        text = "❌ Amount must be greater than zero."
        if edit:
            await _edit_or_answer(message, text, reply_markup=deposit_amount_keyboard())
        else:
            await message.answer(text)
        return
    quote = services.payments.quote(amount, method)
    try:
        topup = await services.deposits.create_pending_payment_reference(db_user["id"], amount, method["id"])
    except ValueError as exc:
        if str(exc) == "PENDING_DEPOSIT_LIMIT":
            await _edit_or_answer(
                message,
                "<b>⚠️ Pending Deposit Limit Reached</b>\n"
                f"{DIVIDER}\n\n"
                "You already have 2 active deposit requests.\n\n"
                "Please complete or wait for review before creating another deposit request.",
                reply_markup=back_to_menu_keyboard(),
            )
            return
        await _edit_or_answer(message, f"❌ Add Balance request failed\n📌 Reason: {exc}", reply_markup=back_to_menu_keyboard())
        return
    deposit_id = topup.get("reference_code") or f"DEP-{topup['id']}"
    await state.update_data(
        amount=str(amount),
        payment_method_id=method["id"],
        method_name=method["name"],
        topup_id=topup["id"],
        deposit_id=deposit_id,
        payment_amount=str(quote["converted_amount"]),
        payment_currency=quote["currency"],
    )
    await state.set_state(DepositStates.confirm)
    text = await _payment_message(
        services,
        "bot.payment.deposit_instruction_text",
        method=method["name"],
        method_emoji=payment_method_emoji(method),
        method_label=payment_method_label(method["name"]),
        transaction_label=transaction_label(method["name"]),
        deposit_id=deposit_id,
        currency=quote["currency"],
        amount=f"{quote['converted_amount']}",
        address=quote["address"],
        exchange_rate=f"1 USD = {quote['exchange_rate']} {quote['currency']}",
        instruction=method.get("instruction_text") or "",
        transaction_id="",
        balance="",
    )
    if edit:
        await _edit_or_answer(message, text, reply_markup=deposit_instruction_keyboard(method["id"], quote["address"], method["name"]))
    else:
        await message.answer(text, reply_markup=deposit_instruction_keyboard(method["id"], quote["address"], method["name"]))


@router.callback_query(DepositCopyCallback.filter())
async def deposit_copy(callback: CallbackQuery, callback_data: DepositCopyCallback, services: ServiceContainer) -> None:
    method = await services.payments.get_active(callback_data.id)
    if not method:
        await callback.answer("Payment method unavailable.", show_alert=True)
        return
    await callback.answer(str(method["address"])[:190], show_alert=True)


@router.callback_query(StateFilter(DepositStates.confirm), DepositActionCallback.filter(F.action == "paid"))
async def deposit_paid(callback: CallbackQuery, state: FSMContext, services: ServiceContainer) -> None:
    await callback.answer()
    data = await state.get_data()
    await state.set_state(DepositStates.txid)
    await _edit_or_answer(
        callback.message,
        txid_prompt_text(
            method_name=str(data.get("method_name") or ""),
            amount=f"{data.get('payment_amount', data.get('amount', ''))} {data.get('payment_currency', services.settings.currency)}",
            reference_type="deposit",
            reference_id=data.get("deposit_id", ""),
        ),
    )


@router.message(DepositStates.txid)
async def deposit_txid(message: Message, state: FSMContext, db_user: dict, services: ServiceContainer) -> None:
    txid = (message.text or "").strip()
    if len(txid) < 4:
        await message.answer("❌ Transaction ID looks too short. Please send the full Transaction ID.")
        return
    data = await state.get_data()
    existing = await services.deposits.get_by_method_and_transaction_id(str(data.get("method_name") or ""), txid)
    if existing:
        await _cancel_duplicate_pending_reference(services, db_user, data, existing)
        await state.clear()
        await _show_duplicate_txid(
            message,
            db_user,
            existing,
            transaction_id=txid,
            method=str(data.get("method_name") or ""),
            flow="add_balance",
        )
        return
    await state.update_data(transaction_id=txid)
    await state.set_state(DepositStates.screenshot)
    await message.answer(
        await _payment_message(services, "bot.payment.proof_text", transaction_id=txid),
        reply_markup=deposit_proof_keyboard(required=await _screenshot_required(services)),
    )


@router.callback_query(StateFilter(DepositStates.screenshot), DepositActionCallback.filter(F.action == "paid"))
async def deposit_back_to_txid(callback: CallbackQuery, state: FSMContext, services: ServiceContainer) -> None:
    await callback.answer()
    data = await state.get_data()
    await state.set_state(DepositStates.txid)
    await _edit_or_answer(
        callback.message,
        txid_prompt_text(
            method_name=str(data.get("method_name") or ""),
            amount=f"{data.get('payment_amount', data.get('amount', ''))} {data.get('payment_currency', services.settings.currency)}",
            reference_type="deposit",
            reference_id=data.get("deposit_id", ""),
        ),
    )


@router.callback_query(StateFilter(DepositStates.screenshot), DepositActionCallback.filter(F.action == "upload_screenshot"))
async def deposit_upload_prompt(callback: CallbackQuery, services: ServiceContainer) -> None:
    await callback.answer()
    await _edit_or_answer(
        callback.message,
        await _payment_message(services, "bot.payment.upload_screenshot_text"),
        reply_markup=deposit_proof_keyboard(required=await _screenshot_required(services)),
    )


@router.callback_query(StateFilter(DepositStates.screenshot), DepositActionCallback.filter(F.action == "skip_screenshot"))
async def deposit_screenshot_skip_callback(callback: CallbackQuery, state: FSMContext, db_user: dict, services: ServiceContainer) -> None:
    if await _screenshot_required(services):
        await callback.answer("Screenshot is required for this payment.", show_alert=True)
        return
    await callback.answer()
    await _finish_deposit(callback.message, state, db_user, services, edit=True)


@router.message(DepositStates.screenshot, F.photo)
async def deposit_screenshot_photo(message: Message, state: FSMContext, db_user: dict, services: ServiceContainer) -> None:
    file_id = message.photo[-1].file_id if message.photo else None
    await state.update_data(screenshot_file_id=file_id)
    await _finish_deposit(message, state, db_user, services)


@router.message(DepositStates.screenshot)
async def deposit_screenshot_skip(message: Message, state: FSMContext, db_user: dict, services: ServiceContainer) -> None:
    if await _screenshot_required(services):
        await message.answer("📸 Screenshot is required for this payment. Please upload a payment screenshot.")
        return
    if (message.text or "").strip().lower() != "skip":
        await message.answer("📸 Please upload a screenshot or send <code>skip</code>.")
        return
    await _finish_deposit(message, state, db_user, services)


async def _finish_deposit(message: Message, state: FSMContext, db_user: dict, services: ServiceContainer, *, edit: bool = False) -> None:
    data = await state.get_data()
    txid = str(data.get("transaction_id") or "").strip()
    existing = await services.deposits.get_by_method_and_transaction_id(str(data.get("method_name") or ""), txid) if txid else None
    if existing:
        await _cancel_duplicate_pending_reference(services, db_user, data, existing)
        await state.clear()
        await _show_duplicate_txid(
            message,
            db_user,
            existing,
            transaction_id=txid,
            method=str(data.get("method_name") or ""),
            flow="add_balance",
        )
        return
    await state.clear()
    target = await _animate_payment_submission(message, edit=edit)
    try:
        if data.get("topup_id"):
            try:
                topup = await services.deposits.submit_pending_payment(
                    topup_id=int(data["topup_id"]),
                    user_id=db_user["id"],
                    transaction_id=data["transaction_id"],
                    screenshot_file_id=data.get("screenshot_file_id"),
                    user_note="",
                )
            except (DuplicateTransactionError, asyncpg.exceptions.UniqueViolationError) as exc:
                if await _show_duplicate_from_exception(target, state, db_user, services, data, exc):
                    return
                raise
        else:
            try:
                topup = await services.deposits.create_pending(
                    user_id=db_user["id"],
                    amount=Decimal(data["amount"]),
                    payment_method_id=int(data["payment_method_id"]),
                    transaction_id=data["transaction_id"],
                    screenshot_file_id=data.get("screenshot_file_id"),
                    user_note="",
                    purpose="balance",
                )
            except (DuplicateTransactionError, asyncpg.exceptions.UniqueViolationError) as exc:
                if await _show_duplicate_from_exception(target, state, db_user, services, data, exc):
                    return
                raise
    except DuplicateTransactionError as exc:
        await _cancel_duplicate_pending_reference(services, db_user, data, exc.existing)
        await _show_duplicate_txid(
            target,
            db_user,
            exc.existing,
            transaction_id=str(data.get("transaction_id") or ""),
            method=str(data.get("method_name") or ""),
            flow="add_balance",
        )
        return
    except asyncpg.exceptions.UniqueViolationError as exc:
        if "topups_unique_pending_txid_idx" in str(exc):
            existing = await services.deposits.get_by_method_and_transaction_id(
                str(data.get("method_name") or ""),
                str(data.get("transaction_id") or ""),
            )
            if existing:
                await _cancel_duplicate_pending_reference(services, db_user, data, existing)
            await _show_duplicate_txid(
                target,
                db_user,
                existing or _fallback_duplicate(str(data.get("method_name") or ""), str(data.get("transaction_id") or "")),
                transaction_id=str(data.get("transaction_id") or ""),
                method=str(data.get("method_name") or ""),
                flow="add_balance",
            )
            return
        raise
    except ValueError as exc:
        if str(exc) == "PENDING_DEPOSIT_LIMIT":
            await _edit_or_answer(
                target,
                "<b>⚠️ Pending Deposit Limit Reached</b>\n"
                f"{DIVIDER}\n\n"
                "You already have 2 active deposit requests.\n\n"
                "Please complete or wait for review before creating another deposit request.",
                reply_markup=back_to_menu_keyboard(),
            )
            return
        await message.answer(f"❌ Add Balance request failed\n📌 Reason: {exc}", reply_markup=back_to_menu_keyboard())
        return
    text = await _payment_message(
        services,
        "bot.payment.deposit_submitted_text",
        order_id=topup.get("reference_code") or f"DEP-{topup['id']}",
        deposit_id=topup.get("reference_code") or f"DEP-{topup['id']}",
        amount=f"{topup['amount']} {services.settings.currency}",
        currency=services.settings.currency,
        method=topup["method"],
        transaction_id=topup["transaction_id"],
        balance=db_user.get("balance", ""),
    )
    await _edit_or_answer(target, text, reply_markup=deposit_submitted_keyboard())
    asyncio.create_task(run_background(_notify_admins(message, services, db_user, topup), logger, "deposit_admin_notify"))


@router.callback_query(MenuCallback.filter(F.action == "deposit_history"))
async def deposit_history_callback(callback: CallbackQuery, db_user: dict, services: ServiceContainer) -> None:
    await callback.answer()
    cache_key = services.cache.key("topups", "history", db_user["id"], "completed", 10)
    rows = await services.cache.get_json(cache_key)
    if rows is None:
        rows = [
            dict(row)
            for row in await services.db.fetch(
                """
                SELECT id, reference_code, amount, method, transaction_id, status, created_at
                FROM topups
                WHERE user_id = $1 AND purpose = 'balance'
                  AND deleted_at IS NULL
                  AND status IN ('approved', 'completed', 'paid')
                ORDER BY created_at DESC
                LIMIT 10
                """,
                db_user["id"],
            )
        ]
        await services.cache.set_json(cache_key, rows, ttl=60)
    if not rows:
        text = (
            "<b>📂 Deposit History</b>\n"
            f"{DIVIDER}\n\n"
            "No completed Add Balance records found."
        )
    else:
        lines = ["<b>📂 Deposit History</b>", DIVIDER, ""]
        for item in rows:
            deposit_ref = html.escape(str(item.get("reference_code") or f"DEP-{item['id']}"))
            txid = html.escape(str(item.get("transaction_id") or "-"))
            lines.extend(
                [
                    f"<b>{deposit_ref}</b>",
                    f"├ 💰 <b>Amount:</b> <b>{item['amount']} {services.settings.currency}</b>",
                    f"├ 🏦 <b>Method:</b> <b>{html.escape(item['method'])}</b>",
                    f"├ 🧾 <b>Transaction ID:</b> <code>{txid}</code>",
                    f"└ 📌 <b>Status:</b> <b>{html.escape(item['status'])}</b>",
                    "",
                ]
            )
        text = "\n".join(lines).rstrip()
    await _edit_or_answer(callback.message, text, reply_markup=back_to_menu_keyboard())


async def _notify_admins(message: Message, services: ServiceContainer, db_user: dict, topup: dict) -> None:
    title = "🛒 Pending Direct Payment Order" if topup.get("purpose") == "order" else "💰 Pending Add Balance"
    text = (
        f"<b>{title}</b>\n\n"
        f"🆔 <b>Payment ID:</b> <code>{topup['id']}</code>\n"
        f"👤 <b>User:</b> <code>{db_user['telegram_id']}</code> @{html.escape(db_user.get('username') or '-')}\n"
        f"💵 <b>USD Amount:</b> <b>{topup['amount']} {services.settings.currency}</b>\n"
        f"💱 <b>Payable:</b> <b>{topup.get('payment_amount', topup['amount'])} {html.escape(str(topup.get('payment_currency') or services.settings.currency))}</b>\n"
        f"🏦 <b>Method:</b> <b>{html.escape(topup['method'])}</b>\n"
        f"🧾 <b>Transaction ID:</b> <code>{html.escape(topup['transaction_id'])}</code>"
    )
    for admin_id in services.settings.admin_ids:
        try:
            if topup.get("screenshot_file_id"):
                await message.bot.send_photo(admin_id, topup["screenshot_file_id"], caption=text, reply_markup=admin_deposit_keyboard(topup["id"]))
            else:
                await message.bot.send_message(admin_id, text, reply_markup=admin_deposit_keyboard(topup["id"]))
        except Exception:
            continue


async def _notify_payment_result(bot: object, services: ServiceContainer, user: dict, topup: dict, status_text: str) -> None:
    if status_text == "approved" and topup.get("direct_order") and not topup.get("order_rejected"):
        order = topup["order"] | {
            "product_name": topup["product_name"],
            "duration_days": topup.get("duration_days"),
            "variant_name": topup.get("variant_name"),
            "delivered_payload": topup.get("delivered_payload"),
            "payment_method": topup.get("method"),
            "transaction_id": topup.get("transaction_id"),
        }
        is_reseller = str(order.get("order_source") or "normal") == "reseller"
        text = (
            reseller_order_success_text(
                product_name=order["product_name"],
                duration_days=order.get("duration_days"),
                variant_name=order.get("variant_name"),
                quantity=int(order.get("quantity") or 1),
                delivered_payload=order.get("delivered_payload"),
            )
            if is_reseller
            else purchase_success_text(
                product_name=order["product_name"],
                duration_days=order.get("duration_days"),
                quantity=int(order.get("quantity") or 1),
                total_paid=order["total_amount"],
                delivered_payload=order.get("delivered_payload"),
                payment_source="direct",
                payment_method=topup.get("method"),
                transaction_id=topup.get("transaction_id"),
            )
        )
        await bot.send_message(
            user["telegram_id"],
            text,
            reply_markup=reseller_purchase_success_keyboard() if is_reseller else purchase_success_keyboard(),
        )
    elif status_text == "approved" and topup.get("order_rejected"):
        await bot.send_message(
            user["telegram_id"],
            "<b>❌ Direct Payment Rejected</b>\n\n"
            f"📌 Reason: {html.escape(topup.get('rejection_reason') or 'Unable to deliver order')}",
        )
    elif status_text == "approved":
        await bot.send_message(
            user["telegram_id"],
            "<b>✅ Add Balance Approved</b>\n\n"
            f"💰 <b>Amount:</b> <b>{topup['amount']} {services.settings.currency}</b>\n"
            f"🏦 <b>Method:</b> <b>{html.escape(topup['method'])}</b>\n"
            f"💵 <b>New Balance:</b> <b>{topup['new_balance']} {services.settings.currency}</b>",
        )
    elif topup.get("purpose") == "order":
        await bot.send_message(
            user["telegram_id"],
            "<b>❌ Direct Payment Rejected</b>\n\n"
            "Reason:\nRejected from Telegram admin review",
        )
    else:
        await bot.send_message(
            user["telegram_id"],
            "<b>❌ Add Balance Rejected</b>\n\n"
            "Reason:\nRejected from Telegram admin review",
        )

    reward = topup.get("referral_reward")
    if status_text == "approved" and reward:
        await bot.send_message(
            reward["telegram_id"],
            "<b>🎁 Referral Bonus Received</b>\n\n"
            f"💰 Amount Added: <b>{reward['bonus']} {services.settings.currency}</b>",
        )


async def _notify_payment_result_for_topup(bot: object, services: ServiceContainer, topup: dict, status_text: str) -> None:
    user = await services.users.get_by_id(topup["user_id"])
    if user:
        await _notify_payment_result(bot, services, user, topup, status_text)


@router.callback_query(AdminDepositCallback.filter())
async def admin_deposit_action(callback: CallbackQuery, callback_data: AdminDepositCallback, services: ServiceContainer) -> None:
    if callback.from_user.id not in services.settings.admin_ids:
        await callback.answer("Admin only.", show_alert=True)
        return
    await callback.answer("Processing...")
    try:
        if callback_data.action == "approve":
            topup = await services.deposits.approve(callback_data.id, callback.from_user.id, "Approved from Telegram")
            status_text = "approved"
        else:
            topup = await services.deposits.reject(callback_data.id, callback.from_user.id, "Rejected from Telegram")
            status_text = "rejected"
    except ValueError as exc:
        await callback.answer(str(exc), show_alert=True)
        return
    schedule_stock_out_admin_notification(callback.bot, services.settings, topup.get("stock_out_event"))
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    asyncio.create_task(
        run_background(
            _notify_payment_result_for_topup(callback.bot, services, topup, status_text),
            logger,
            "admin_payment_result_notify",
        )
    )


@router.callback_query(StateFilter(None), DepositMethodCallback.filter())
async def stale_deposit_method(
    callback: CallbackQuery,
    callback_data: DepositMethodCallback,
    state: FSMContext,
    db_user: dict,
    services: ServiceContainer,
) -> None:
    await callback.answer()
    data = await state.get_data()
    amount = data.get("amount")
    current_state = await state.get_state()
    logger.debug(
        "stale_deposit_method amount=%s method_id=%s state=%s user_id=%s",
        amount,
        callback_data.id,
        current_state,
        callback.from_user.id if callback.from_user else None,
    )
    if amount:
        await callback.answer()
        method = await services.payments.get_active(callback_data.id)
        if not method:
            await _edit_or_answer(callback.message, "<b>❌ Payment method unavailable.</b>", reply_markup=back_to_menu_keyboard())
            return
        await _send_deposit_instructions(callback.message, state, db_user, method, Decimal(str(amount)), services, edit=True)
        return
    await callback.answer("⚠️ Session expired. Please start deposit again.", show_alert=True)
