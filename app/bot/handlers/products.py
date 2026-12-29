from __future__ import annotations

import asyncio
import html
import logging
from decimal import Decimal, InvalidOperation

import asyncpg

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, LabeledPrice, Message

from app.bot.callbacks import CategoryCallback, CheckoutCallback, CheckoutMethodCallback, MenuCallback, ProductCallback
from app.bot.keyboards import (
    admin_deposit_keyboard,
    back_to_menu_keyboard,
    balance_confirm_keyboard,
    checkout_proof_keyboard,
    checkout_payment_keyboard,
    direct_payment_instruction_keyboard,
    duplicate_txid_same_user_keyboard,
    duplicate_txid_used_keyboard,
    insufficient_balance_keyboard,
    payment_submitted_keyboard,
    payment_session_cancelled_keyboard,
    product_plan_keyboard,
    products_keyboard,
    purchase_success_keyboard,
    reseller_balance_confirm_keyboard,
    reseller_purchase_success_keyboard,
    stars_invoice_cancel_keyboard,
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
from app.bot.states import CheckoutStates, SearchStates
from app.bot.stock_alerts import schedule_stock_out_admin_notification
from app.bot.stars_cleanup import cleanup_stars_messages
from app.bot.telegram import safe_edit_or_answer
from app.core.perf import run_background
from app.services.container import ServiceContainer
from app.services.deposits import DuplicateTransactionError

router = Router(name="products")
DIVIDER = "━━━━━━━━━━━━━━━━━━━━"
logger = logging.getLogger(__name__)


def _is_reseller_access_error(exc: ValueError) -> bool:
    return str(exc) in {
        "RESELLER_DISABLED",
        "RESELLER_ACCESS_DENIED",
        "RESELLER_PRICE_UNAVAILABLE",
        "RESELLER_PRICE_CHANGED",
    }


async def _edit_or_answer(message: Message, text: str, *, reply_markup=None) -> None:
    await safe_edit_or_answer(message, text, reply_markup=reply_markup)


async def _payment_message(services: ServiceContainer, key: str, **values: object) -> str:
    default = PAYMENT_MESSAGE_DEFAULTS[key]
    template = await services.app_settings.get(key, default)
    template = payment_instruction_template(key, template)
    return render_message_template(template, **values)


def _direct_order_reference(data: dict) -> str:
    order_id = str(data.get("direct_order_id") or "").strip()
    return f"ORD-{order_id}" if order_id else "-"


def _direct_txid_prompt(data: dict, currency: str) -> str:
    return txid_prompt_text(
        method_name=str(data.get("method_name") or ""),
        amount=f"{data.get('payment_amount', data.get('total', ''))} {data.get('payment_currency', currency)}",
        reference_type="order",
        reference_id=_direct_order_reference(data),
    )


def _duplicate_txid_markup(flow: str, same_user: bool):
    return duplicate_txid_same_user_keyboard(flow) if same_user else duplicate_txid_used_keyboard(flow)


def _fallback_duplicate(method: str, transaction_id: str) -> dict:
    return {
        "id": 0,
        "user_id": 0,
        "method": method,
        "transaction_id": transaction_id,
        "status": "submitted",
        "purpose": "order",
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


async def _cancel_duplicate_pending_order(
    services: ServiceContainer,
    db_user: dict,
    data: dict,
    existing: dict,
) -> None:
    order_id = data.get("direct_order_id")
    if not order_id:
        return
    try:
        if int(order_id) == int(existing.get("order_id") or 0):
            return
    except (TypeError, ValueError):
        return
    await services.db.execute(
        """
        UPDATE orders
        SET status = 'cancelled',
            rejected_reason = COALESCE(rejected_reason, 'Duplicate transaction ID submission'),
            updated_at = now()
        WHERE id = $1
          AND user_id = $2
          AND payment_source = 'direct'
          AND status IN ('pending', 'unpaid', 'awaiting_payment')
        """,
        int(order_id),
        db_user["id"],
    )
    await services.cache.delete_pattern(services.cache.key("orders", "history", db_user["id"], "*"))
    await services.cache.delete(
        services.cache.key("user", "account_summary", db_user["id"]),
        services.cache.key("profile", db_user["id"]),
    )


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
        await _cancel_duplicate_pending_order(services, db_user, data, existing)
    await state.clear()
    await _show_duplicate_txid(
        target,
        db_user,
        existing or _fallback_duplicate(str(data.get("method_name") or ""), str(data.get("transaction_id") or "")),
        transaction_id=str(data.get("transaction_id") or ""),
        method=str(data.get("method_name") or ""),
        flow="direct_purchase",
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


def _duration_label(days: int | None) -> str:
    if not days:
        return "Custom"
    days = int(days)
    if days == 1:
        return "1 Day"
    if days == 30:
        return "1 Month"
    if days % 30 == 0:
        return f"{days // 30} Months"
    return f"{days} Days"


def _duration_sort_key(product: dict) -> tuple[int, Decimal]:
    return (int(product.get("duration_days") or 999999), money(product.get("price")))


def _group_key(product: dict) -> str:
    return str(product.get("name") or "").strip().casefold()


def _unique_products(products: list[dict]) -> list[dict]:
    groups: dict[str, list[dict]] = {}
    for product in products:
        groups.setdefault(_group_key(product), []).append(product)
    representatives: list[dict] = []
    for plans in groups.values():
        representatives.append(sorted(plans, key=_duration_sort_key)[0])
    return sorted(representatives, key=lambda item: str(item.get("name") or "").casefold())


def _plans_for_product(products: list[dict], product: dict) -> list[dict]:
    plans = [item for item in products if _group_key(item) == _group_key(product)]
    if not plans:
        plans = [product]
    return sorted(plans, key=_duration_sort_key)


def _stock_status(product: dict) -> str:
    return "✅ In Stock" if int(product.get("stock_count") or 0) > 0 else "❌ Out of Stock"


def _product_list_text(empty: bool = False) -> str:
    if empty:
        return (
            "<b>📦 ASTRO SHOP PRODUCTS</b>\n"
            f"{DIVIDER}\n\n"
            "❌ <b>No products are available right now.</b>\n\n"
            "Please check back soon or contact support."
        )
    return (
        "<b>📦 ASTRO SHOP PRODUCTS</b>\n"
        f"{DIVIDER}\n\n"
        "<b>Choose a product below:</b>"
    )


def _category_text(empty: bool = False) -> str:
    if empty:
        return (
            "<b>📦 ASTRO SHOP PRODUCTS</b>\n"
            f"{DIVIDER}\n\n"
            "❌ <b>No product categories are available right now.</b>\n\n"
            "Please check back soon or contact support."
        )
    return (
        "<b>📂 ASTRO SHOP CATEGORIES</b>\n"
        f"{DIVIDER}\n\n"
        "<b>Choose a category below:</b>"
    )


def _product_plan_text(product: dict, plans: list[dict]) -> str:
    lines = [
        f"<b>🛒 {html.escape(str(product['name']).upper())}</b>",
        DIVIDER,
        "",
        "<b>📊 STOCK & PRICING:</b>",
        "",
    ]
    for index, plan in enumerate(plans):
        branch = "└" if index == len(plans) - 1 else "├"
        child = " " if index == len(plans) - 1 else "│"
        lines.extend(
            [
                f"{branch} ⏱ <b>{plan.get('variant_name') or _duration_label(plan.get('duration_days'))}</b>",
                f"{child} ├ <b>{_stock_status(plan)}</b>",
                f"{child} └ 💰 <b>${money(plan.get('price'))}</b>",
                "",
            ]
        )
    lines.extend([DIVIDER, "", "🎯 <b>SELECT YOUR PLAN:</b>"])
    return "\n".join(lines)


def _payment_page_text(product: dict, amount: Decimal, balance: Decimal) -> str:
    return (
        "<b>💳 ASTRO SHOP PAYMENT</b>\n"
        f"{DIVIDER}\n\n"
        f"🎮 <b>{html.escape(product['name'])}</b>\n"
        f"⏱ <b>Duration:</b> <b>{product.get('variant_name') or _duration_label(product.get('duration_days'))}</b>\n"
        f"💰 <b>Price:</b> <b>${amount}</b>\n\n"
        f"💵 <b>Your Balance:</b> <b>${balance}</b>\n\n"
        "<b>💰 CHOOSE PAYMENT:</b>"
    )


def _balance_confirm_text(product: dict, total: Decimal, balance: Decimal) -> str:
    return (
        "<b>⚠️ CONFIRM PURCHASE</b>\n"
        f"{DIVIDER}\n\n"
        f"📦 <b>Product:</b> <b>{html.escape(product['name'])}</b>\n"
        f"⏱ <b>Duration:</b> <b>{product.get('variant_name') or _duration_label(product.get('duration_days'))}</b>\n"
        f"💰 <b>Price:</b> <b>${total}</b>\n\n"
        f"💵 <b>Current Balance:</b> <b>${balance}</b>\n"
        f"💳 <b>New Balance:</b> <b>${(balance - total).quantize(Decimal('0.01'))}</b>"
    )


async def _show_shop(message: Message, services: ServiceContainer, *, edit: bool = False) -> None:
    all_products = await services.products.list_products(category_id=None)
    products = _unique_products(all_products)
    text = _product_list_text(empty=not products)
    markup = products_keyboard(products, None) if products else back_to_menu_keyboard()
    if edit:
        await _edit_or_answer(message, text, reply_markup=markup)
    else:
        await message.answer(text, reply_markup=markup)


async def _show_product_list(message: Message, services: ServiceContainer, category_id: int | None, *, edit: bool = False) -> None:
    if category_id == 0:
        raw_products = [product for product in await services.products.list_products(category_id=None) if not product.get("category_id")]
    else:
        raw_products = await services.products.list_products(category_id=category_id)
    products = _unique_products(raw_products)
    text = _product_list_text(empty=not products)
    markup = products_keyboard(products, category_id) if products else products_keyboard([], category_id)
    if edit:
        await _edit_or_answer(message, text, reply_markup=markup)
    else:
        await message.answer(text, reply_markup=markup)


async def _show_product_plans(
    message: Message,
    product_id: int,
    services: ServiceContainer,
    *,
    user_id: int | None = None,
    edit: bool = True,
) -> None:
    plans = await services.products.plans_for_product(product_id, user_id=user_id)
    if not plans:
        if edit:
            await _edit_or_answer(message, "❌ Product unavailable.", reply_markup=back_to_menu_keyboard())
        else:
            await message.answer("❌ Product unavailable.", reply_markup=back_to_menu_keyboard())
        return
    product = next((item for item in plans if int(item["id"]) == int(product_id)), plans[0])
    text = _product_plan_text(product, plans)
    markup = product_plan_keyboard(plans, product["id"])
    if edit:
        await _edit_or_answer(message, text, reply_markup=markup)
    else:
        await message.answer(text, reply_markup=markup)


async def _show_payment_methods(
    message: Message,
    state: FSMContext,
    product: dict,
    db_user: dict,
    services: ServiceContainer,
    *,
    edit: bool = True,
) -> None:
    total = money(product["price"])
    methods, stars_config = await asyncio.gather(
        services.payments.active(),
        services.stars.config(),
    )
    if product.get("ranger_plan_id") is not None:
        methods = []
        stars_config = dict(stars_config)
        stars_config["enabled"] = False
    await state.set_state(CheckoutStates.payment)
    await state.update_data(product_id=product["id"], quantity=1, total=str(total), order_source="normal")
    text = _payment_page_text(product, total, money(db_user["balance"]))
    markup = checkout_payment_keyboard(
        product["id"],
        methods,
        total,
        stars_enabled=bool(stars_config["enabled"]),
    )
    if edit:
        await _edit_or_answer(message, text, reply_markup=markup)
    else:
        await message.answer(text, reply_markup=markup)


async def _show_payment_from_state(callback: CallbackQuery, state: FSMContext, db_user: dict, services: ServiceContainer) -> None:
    data = await state.get_data()
    product = await _checkout_product(data, db_user, services)
    if not product:
        await state.clear()
        await callback.answer("Product unavailable.", show_alert=True)
        return
    await _show_payment_methods(callback.message, state, product, db_user, services, edit=True)


async def _checkout_product(data: dict, db_user: dict, services: ServiceContainer) -> dict | None:
    product_id = int(data["product_id"])
    if data.get("order_source") == "reseller":
        try:
            return await services.resellers.product(db_user["id"], product_id)
        except PermissionError:
            return None
    return await services.products.detail(product_id, user_id=db_user["id"])


@router.message(F.text.in_({"🛍 Shop Now", "🛍 Products", "📦 Products"}))
async def products_menu(message: Message, services: ServiceContainer) -> None:
    await _show_shop(message, services)


@router.callback_query(MenuCallback.filter(F.action == "shop"))
async def products_menu_callback(callback: CallbackQuery, services: ServiceContainer) -> None:
    await callback.answer()
    await _show_shop(callback.message, services, edit=True)


@router.callback_query(CategoryCallback.filter())
async def category_callback(
    callback: CallbackQuery,
    callback_data: CategoryCallback,
    state: FSMContext,
    services: ServiceContainer,
) -> None:
    if callback_data.action == "categories":
        await callback.answer()
        await _show_shop(callback.message, services, edit=True)
        return
    if callback_data.action == "back":
        await callback.answer()
        await _show_shop(callback.message, services, edit=True)
        return
    if callback_data.action == "general":
        await callback.answer()
        await _show_product_list(callback.message, services, 0, edit=True)
        return
    if callback_data.action == "search":
        await callback.answer()
        await state.set_state(SearchStates.query)
        await _edit_or_answer(callback.message, "🔎 <b>Send a product name or keyword.</b>", reply_markup=back_to_menu_keyboard())
        return
    await callback.answer()
    await _show_product_list(callback.message, services, callback_data.id, edit=True)


@router.message(SearchStates.query)
async def search_products(message: Message, state: FSMContext, services: ServiceContainer) -> None:
    await state.clear()
    if not message.text or len(message.text.strip()) < 2:
        await message.answer("🔎 Please send at least 2 characters.")
        return
    products = _unique_products(await services.products.search(message.text))
    await message.answer(
        _product_list_text(empty=not products),
        reply_markup=products_keyboard(products, None) if products else back_to_menu_keyboard(),
    )


@router.callback_query(ProductCallback.filter())
async def product_callback(
    callback: CallbackQuery,
    callback_data: ProductCallback,
    state: FSMContext,
    db_user: dict,
    services: ServiceContainer,
) -> None:
    if callback_data.action == "soldout":
        await callback.answer("❌ Out of Stock", show_alert=True)
        return
    if callback_data.action == "list":
        await callback.answer(cache_time=1)
        await _show_product_list(callback.message, services, None, edit=True)
        return
    if callback_data.action == "detail":
        await callback.answer()
        await _show_product_plans(callback.message, callback_data.id, services, user_id=db_user["id"], edit=True)
        return
    plans = await services.products.plans_for_product(callback_data.id, user_id=db_user["id"])
    product = next((item for item in plans if int(item["id"]) == int(callback_data.id)), None)
    if not product:
        await callback.answer("Product unavailable", show_alert=True)
        return
    if int(product.get("stock_count") or 0) <= 0:
        await callback.answer("❌ Out of Stock", show_alert=True)
        return
    if callback_data.action == "coupon":
        await callback.answer()
        await state.set_state(CheckoutStates.coupon)
        await state.update_data(product_id=product["id"], order_source="normal")
        await _edit_or_answer(callback.message, "🎟 <b>Send your coupon code.</b>", reply_markup=back_to_menu_keyboard())
        return
    if callback_data.action == "buy":
        await callback.answer()
        await _show_payment_methods(callback.message, state, product, db_user, services, edit=True)


@router.message(CheckoutStates.quantity)
async def checkout_quantity(message: Message, state: FSMContext, db_user: dict, services: ServiceContainer) -> None:
    try:
        quantity = int((message.text or "").strip())
    except ValueError:
        await message.answer("❌ Please enter a valid quantity, for example: <code>1</code>")
        return
    if quantity < 1 or quantity > 50:
        await message.answer("❌ Quantity must be between 1 and 50.")
        return
    data = await state.get_data()
    product = await services.products.detail(int(data["product_id"]), user_id=db_user["id"])
    if not product or int(product.get("stock_count") or 0) < quantity:
        await message.answer("❌ Not enough stock available.\nPlease try a lower quantity or contact support.")
        return
    total = (money(product["price"]) * quantity).quantize(Decimal("0.01"))
    methods, stars_config = await asyncio.gather(
        services.payments.active(),
        services.stars.config(),
    )
    if product.get("ranger_plan_id") is not None:
        methods = []
        stars_config = dict(stars_config) | {"enabled": False}
    await state.update_data(quantity=quantity, total=str(total))
    await state.set_state(CheckoutStates.payment)
    await message.answer(
        _payment_page_text(product, total, Decimal("0.00")),
        reply_markup=checkout_payment_keyboard(
            product["id"],
            methods,
            total,
            stars_enabled=bool(stars_config["enabled"]),
        ),
    )


async def _start_stars_checkout(
    callback: CallbackQuery,
    state: FSMContext,
    data: dict,
    product: dict,
    db_user: dict,
    services: ServiceContainer,
) -> None:
    try:
        order = await services.orders.create_pending_stars_order(
            user_id=db_user["id"],
            product_id=int(product["id"]),
            quantity=int(data.get("quantity") or 1),
            order_source=str(data.get("order_source") or "normal"),
            expected_subtotal=(
                Decimal(str(data["total"])) if data.get("order_source") == "reseller" else None
            ),
        )
    except ValueError as exc:
        if str(exc) == "STARS_DISABLED":
            await callback.answer("Telegram Stars Pay is currently disabled.", show_alert=True)
        elif str(exc) == "OUT_OF_STOCK":
            await callback.answer("❌ Out of Stock", show_alert=True)
        elif _is_reseller_access_error(exc):
            await callback.answer("Reseller price or access is no longer available.", show_alert=True)
        else:
            await callback.answer(str(exc), show_alert=True)
        return

    variant = product.get("variant_name") or _duration_label(product.get("duration_days"))
    instruction = html.escape(str(order.get("stars_instruction_text") or ""))
    text = (
        "<b>⭐ Telegram Stars Pay</b>\n"
        f"{DIVIDER}\n\n"
        "You are going to pay with Telegram Stars.\n\n"
        f"📦 <b>Product:</b> {html.escape(str(product['name']))}\n"
        f"⏳ <b>Duration:</b> {html.escape(str(variant))}\n"
        f"💵 <b>Price:</b> ${money(order['total_amount'])}\n"
        f"⭐ <b>Stars Required:</b> {int(order['stars_amount'])}\n\n"
        f"{instruction}"
    )
    current_message_id = int(callback.message.message_id)
    if order.get("superseded_messages"):
        asyncio.create_task(
            run_background(
                cleanup_stars_messages(
                    callback.bot,
                    callback.from_user.id,
                    order["superseded_messages"],
                    exclude_message_ids={current_message_id},
                ),
                logger,
                f"stars_superseded_cleanup:{order['id']}",
            )
        )
    title = f"ASTRO SHOP — {product['name']}"[:32]
    description = f"{variant} access for {product['name']}"[:255]
    invoice_message = None
    try:
        edit_task = asyncio.create_task(_edit_or_answer(callback.message, text, reply_markup=None))
        invoice_task = asyncio.create_task(
            callback.bot.send_invoice(
                chat_id=callback.from_user.id,
                title=title,
                description=description,
                payload=str(order["stars_invoice_payload"]),
                provider_token="",
                currency="XTR",
                prices=[LabeledPrice(label=str(product["name"])[:32], amount=int(order["stars_amount"]))],
                start_parameter=f"stars_{order['id']}",
                reply_markup=stars_invoice_cancel_keyboard(int(order["id"]), int(order["stars_amount"])),
            )
        )
        edit_result, invoice_result = await asyncio.gather(edit_task, invoice_task, return_exceptions=True)
        if isinstance(edit_result, BaseException):
            logger.warning("STARS_INSTRUCTION_EDIT_FAILED order_id=%s", order["id"])
        if isinstance(invoice_result, BaseException):
            raise invoice_result
        invoice_message = invoice_result
        try:
            await services.orders.save_stars_message_ids(
                int(order["id"]),
                int(db_user["id"]),
                instruction_message_id=current_message_id,
                invoice_message_id=int(invoice_message.message_id),
                cancel_message_id=None,
            )
        except Exception as exc:
            logger.warning(
                "STARS_MESSAGE_IDS_SAVE_FAILED order_id=%s error=%s",
                order["id"],
                type(exc).__name__,
            )
    except Exception:
        logger.exception("STARS_INVOICE_SEND_FAILED order_id=%s user_id=%s", order["id"], db_user["id"])
        await services.orders.cancel_pending_stars_order(
            order["id"],
            db_user["id"],
            "Telegram Stars invoice creation failed",
        )
        if invoice_message is not None:
            asyncio.create_task(
                run_background(
                    cleanup_stars_messages(
                        callback.bot,
                        callback.from_user.id,
                        {"invoice": invoice_message.message_id},
                    ),
                    logger,
                    f"stars_failed_invoice_cleanup:{order['id']}",
                )
            )
        await _edit_or_answer(
            callback.message,
            "<b>❌ Telegram Stars invoice unavailable.</b>\n\nPlease try again later.",
            reply_markup=back_to_menu_keyboard(),
        )
        await state.clear()
        return
    await state.clear()
    asyncio.create_task(
        run_background(
            _expire_unopened_stars_invoice(int(order["id"]), services),
            logger,
            f"stars_invoice_expiry:{order['id']}",
        )
    )


async def _expire_unopened_stars_invoice(order_id: int, services: ServiceContainer) -> None:
    await asyncio.sleep(910)
    await services.orders.expire_stars_order(order_id)


@router.callback_query(StateFilter(CheckoutStates.payment), CheckoutCallback.filter())
async def checkout_payment(
    callback: CallbackQuery,
    callback_data: CheckoutCallback,
    state: FSMContext,
    db_user: dict,
    services: ServiceContainer,
) -> None:
    data = await state.get_data()
    product_id = int(data["product_id"])
    if callback_data.action == "back":
        await callback.answer()
        await state.clear()
        await _show_product_plans(callback.message, product_id, services, user_id=db_user["id"], edit=True)
        return
    product = await _checkout_product(data, db_user, services)
    if not product:
        await state.clear()
        await callback.answer("Product unavailable.", show_alert=True)
        return
    quantity = int(data.get("quantity") or 1)
    if callback_data.action == "back_payment":
        await callback.answer()
        await _show_payment_methods(callback.message, state, product, db_user, services, edit=True)
        return
    if int(product.get("stock_count") or 0) < quantity:
        await state.clear()
        await callback.answer("❌ Not enough stock available.", show_alert=True)
        return
    total = Decimal(str(data["total"])).quantize(Decimal("0.01"))
    if callback_data.action == "coupon":
        await callback.answer()
        await state.set_state(CheckoutStates.coupon)
        await _edit_or_answer(callback.message, "🎟 <b>Send your coupon code.</b>", reply_markup=back_to_menu_keyboard())
        return
    if callback_data.action == "stars":
        await callback.answer()
        await _start_stars_checkout(callback, state, data, product, db_user, services)
        return
    if callback_data.action == "balance":
        balance = money(db_user["balance"])
        if balance < total:
            await callback.answer()
            await _edit_or_answer(
                callback.message,
                "<b>⚠️ Insufficient Balance</b>\n\nYour balance is not enough to purchase this product.",
                reply_markup=insufficient_balance_keyboard(product_id),
            )
            return
        await callback.answer()
        await _edit_or_answer(
            callback.message,
            _balance_confirm_text(product, total, balance),
            reply_markup=(
                reseller_balance_confirm_keyboard(product_id, int(data.get("reseller_page") or 1))
                if data.get("order_source") == "reseller"
                else balance_confirm_keyboard(product_id)
            ),
        )
        return
    if callback_data.action == "confirm_balance":
        await callback.answer()
        purchase_lock = services.cache.key("purchase", "confirm", db_user["id"], product_id)
        if services.cache.client is not None:
            acquired = await services.cache.client.set(purchase_lock, "1", nx=True, ex=90)
            if not acquired:
                await callback.answer()
                return
        try:
            order = await services.orders.buy_product(
                db_user["id"],
                product_id,
                quantity=quantity,
                order_source=str(data.get("order_source") or "normal"),
                expected_subtotal=(
                    Decimal(str(data["total"])) if data.get("order_source") == "reseller" else None
                ),
            )
        except ValueError as exc:
            if str(exc) == "OUT_OF_STOCK":
                await _edit_or_answer(callback.message, "❌ Not enough stock available.\nPlease try a lower quantity or contact support.")
            elif "Insufficient balance" in str(exc):
                await _edit_or_answer(
                    callback.message,
                    "<b>⚠️ Insufficient Balance</b>\n\nYour balance is not enough to purchase this product.",
                    reply_markup=insufficient_balance_keyboard(product_id),
                )
            elif _is_reseller_access_error(exc):
                await _edit_or_answer(
                    callback.message,
                    "<b>⚠️ Reseller Purchase Unavailable</b>\n\n"
                    "Your reseller access or this reseller price is no longer active.",
                    reply_markup=back_to_menu_keyboard(),
                )
            else:
                await _edit_or_answer(callback.message, f"❌ {html.escape(str(exc))}", reply_markup=back_to_menu_keyboard())
            if services.cache.client is not None:
                await services.cache.delete(purchase_lock)
            return
        await state.clear()
        await _send_purchase_success(callback.message, order, services, edit=True)
        await callback.answer("Purchase successful")
        if services.cache.client is not None:
            await services.cache.delete(purchase_lock)


async def _show_direct_payment_instructions(
    callback: CallbackQuery,
    method_id: int,
    state: FSMContext,
    db_user: dict,
    services: ServiceContainer,
) -> None:
    data = await state.get_data()
    method = await services.payments.get_active(method_id)
    if not method:
        await callback.answer("Payment method unavailable.", show_alert=True)
        return
    product = await _checkout_product(data, db_user, services)
    if not product:
        await callback.answer("Product unavailable.", show_alert=True)
        return
    order = None
    if data.get("direct_order_id"):
        row = await services.db.fetchrow(
            """
            SELECT o.*, p.name AS product_name, p.duration_days
            FROM orders o
            JOIN products p ON p.id = o.product_id
            WHERE o.id = $1
              AND o.user_id = $2
              AND o.status IN ('pending', 'unpaid', 'awaiting_payment')
              AND o.payment_source = 'direct'
            """,
            int(data["direct_order_id"]),
            db_user["id"],
        )
        if row:
            order = dict(row)
            await services.db.execute(
                "UPDATE orders SET payment_method = $1, updated_at = now() WHERE id = $2",
                method["name"],
                order["id"],
            )
    if order is None:
        try:
            order = await services.orders.create_pending_direct_order(
                user_id=db_user["id"],
                product_id=int(data["product_id"]),
                quantity=int(data.get("quantity") or 1),
                payment_method_name=method["name"],
                order_source=str(data.get("order_source") or "normal"),
            )
        except ValueError as exc:
            if str(exc) == "PENDING_ORDER_LIMIT":
                await _edit_or_answer(
                    callback.message,
                    "<b>⚠️ Pending Order Limit Reached</b>\n"
                    f"{DIVIDER}\n\n"
                    "You already have 2 active orders waiting for payment.\n\n"
                    "Complete an existing order before creating a new one.",
                    reply_markup=back_to_menu_keyboard(),
                )
                return
            if str(exc) == "OUT_OF_STOCK":
                await callback.answer("❌ Out of Stock", show_alert=True)
                return
            if _is_reseller_access_error(exc):
                await _edit_or_answer(
                    callback.message,
                    "<b>⚠️ Reseller Purchase Unavailable</b>\n\n"
                    "Your reseller access or this reseller price is no longer active.",
                    reply_markup=back_to_menu_keyboard(),
                )
                return
            await callback.answer(str(exc), show_alert=True)
            return
    amount = Decimal(str(order["total_amount"])).quantize(Decimal("0.01"))
    quote = services.payments.quote(amount, method)
    await state.update_data(
        total=str(amount),
        payment_method_id=method["id"],
        method_name=method["name"],
        direct_order_id=order["id"],
        payment_amount=str(quote["converted_amount"]),
        payment_currency=quote["currency"],
    )
    await state.set_state(CheckoutStates.direct_screenshot)
    text = await _payment_message(
        services,
        "bot.payment.direct_instruction_text",
        product=product["name"],
        duration=product.get("variant_name") or _duration_label(product.get("duration_days")),
        method=method["name"],
        method_emoji=payment_method_emoji(method),
        method_label=payment_method_label(method["name"]),
        transaction_label=transaction_label(method["name"]),
        order_id=f"ORD-{order['id']}",
        currency=quote["currency"],
        amount=f"{quote['converted_amount']}",
        address=quote["address"],
        exchange_rate=f"1 USD = {quote['exchange_rate']} {quote['currency']}",
        instruction=method.get("instruction_text") or "",
        transaction_id="",
    )
    await _edit_or_answer(
        callback.message,
        text,
        reply_markup=direct_payment_instruction_keyboard(method["id"], quote["address"], method["name"]),
    )


@router.callback_query(StateFilter(CheckoutStates.payment), CheckoutMethodCallback.filter())
async def checkout_method_from_payment(
    callback: CallbackQuery,
    callback_data: CheckoutMethodCallback,
    state: FSMContext,
    db_user: dict,
    services: ServiceContainer,
) -> None:
    await callback.answer()
    await _show_direct_payment_instructions(callback, callback_data.id, state, db_user, services)


@router.callback_query(
    StateFilter(CheckoutStates.direct_screenshot, CheckoutStates.direct_txid, CheckoutStates.direct_note),
    CheckoutCallback.filter(F.action == "back_payment"),
)
async def checkout_direct_back_payment(callback: CallbackQuery, state: FSMContext, db_user: dict, services: ServiceContainer) -> None:
    await callback.answer()
    await _show_payment_from_state(callback, state, db_user, services)


@router.callback_query(
    StateFilter(CheckoutStates.direct_screenshot, CheckoutStates.direct_txid, CheckoutStates.direct_note),
    CheckoutCallback.filter(F.action == "cancel_direct"),
)
async def checkout_direct_cancel(callback: CallbackQuery, state: FSMContext, db_user: dict, services: ServiceContainer) -> None:
    await callback.answer()
    data = await state.get_data()
    order_id = data.get("direct_order_id")
    if order_id:
        await services.db.execute(
            """
            UPDATE orders
            SET status = 'cancelled', updated_at = now()
            WHERE id = $1
              AND user_id = $2
              AND payment_source = 'direct'
              AND status IN ('pending', 'unpaid', 'awaiting_payment')
            """,
            int(order_id),
            db_user["id"],
        )
        await services.cache.delete_pattern(services.cache.key("orders", "history", db_user["id"], "*"))
        await services.cache.delete(
            services.cache.key("user", "account_summary", db_user["id"]),
            services.cache.key("profile", db_user["id"]),
        )
    await state.clear()
    await _edit_or_answer(
        callback.message,
        payment_session_cancelled_text(),
        reply_markup=payment_session_cancelled_keyboard(),
    )


@router.callback_query(
    StateFilter(CheckoutStates.direct_screenshot, CheckoutStates.direct_txid, CheckoutStates.direct_note),
    CheckoutCallback.filter(F.action == "paid"),
)
async def checkout_direct_paid(callback: CallbackQuery, state: FSMContext, services: ServiceContainer) -> None:
    await callback.answer()
    data = await state.get_data()
    await state.set_state(CheckoutStates.direct_txid)
    await _edit_or_answer(callback.message, _direct_txid_prompt(data, services.settings.currency))


@router.message(CheckoutStates.direct_screenshot, F.photo)
async def checkout_direct_screenshot_photo(message: Message, state: FSMContext, services: ServiceContainer) -> None:
    file_id = message.photo[-1].file_id if message.photo else None
    await state.update_data(screenshot_file_id=file_id)
    await state.set_state(CheckoutStates.direct_txid)
    data = await state.get_data()
    await message.answer(_direct_txid_prompt(data, services.settings.currency))


@router.message(CheckoutStates.direct_screenshot)
async def checkout_direct_screenshot_skip(message: Message, state: FSMContext, services: ServiceContainer) -> None:
    if (message.text or "").strip().lower() != "skip":
        await message.answer("📸 Tap <b>I Have Paid</b>, upload a screenshot, or send <code>skip</code>.")
        return
    await state.set_state(CheckoutStates.direct_txid)
    data = await state.get_data()
    await message.answer(_direct_txid_prompt(data, services.settings.currency))


@router.message(CheckoutStates.direct_txid, F.photo)
async def checkout_direct_txid_screenshot(message: Message, state: FSMContext, services: ServiceContainer) -> None:
    file_id = message.photo[-1].file_id if message.photo else None
    await state.update_data(screenshot_file_id=file_id)
    data = await state.get_data()
    await message.answer(_direct_txid_prompt(data, services.settings.currency))


@router.message(CheckoutStates.direct_txid)
async def checkout_direct_txid(message: Message, state: FSMContext, db_user: dict, services: ServiceContainer) -> None:
    txid = (message.text or "").strip()
    if len(txid) < 4:
        await message.answer("❌ Transaction ID looks too short. Please send the full Transaction ID.")
        return
    data = await state.get_data()
    existing = await services.deposits.get_by_method_and_transaction_id(str(data.get("method_name") or ""), txid)
    if existing:
        await _cancel_duplicate_pending_order(services, db_user, data, existing)
        await state.clear()
        await _show_duplicate_txid(
            message,
            db_user,
            existing,
            transaction_id=txid,
            method=str(data.get("method_name") or ""),
            flow="direct_purchase",
        )
        return
    await state.update_data(transaction_id=txid)
    await state.set_state(CheckoutStates.direct_note)
    await message.answer(
        await _payment_message(services, "bot.payment.proof_text", transaction_id=txid),
        reply_markup=checkout_proof_keyboard(required=await _screenshot_required(services)),
    )


@router.callback_query(StateFilter(CheckoutStates.direct_note), CheckoutCallback.filter(F.action == "upload_screenshot"))
async def checkout_direct_upload_prompt(callback: CallbackQuery, services: ServiceContainer) -> None:
    await callback.answer()
    await _edit_or_answer(
        callback.message,
        await _payment_message(services, "bot.payment.upload_screenshot_text"),
        reply_markup=checkout_proof_keyboard(required=await _screenshot_required(services)),
    )


@router.callback_query(StateFilter(CheckoutStates.direct_note), CheckoutCallback.filter(F.action == "skip_screenshot"))
async def checkout_direct_skip_screenshot(callback: CallbackQuery, state: FSMContext, db_user: dict, services: ServiceContainer) -> None:
    if await _screenshot_required(services):
        await callback.answer("Screenshot is required for this payment.", show_alert=True)
        return
    await callback.answer()
    await _finish_direct_payment(callback.message, state, db_user, services, edit=True)


@router.message(CheckoutStates.direct_note, F.photo)
async def checkout_direct_proof_photo(message: Message, state: FSMContext, db_user: dict, services: ServiceContainer) -> None:
    file_id = message.photo[-1].file_id if message.photo else None
    await state.update_data(screenshot_file_id=file_id)
    await _finish_direct_payment(message, state, db_user, services)


@router.message(CheckoutStates.direct_note)
async def checkout_direct_proof_message(message: Message, state: FSMContext, db_user: dict, services: ServiceContainer) -> None:
    if await _screenshot_required(services):
        await message.answer("📸 Screenshot is required for this payment. Please upload a payment screenshot.")
        return
    if (message.text or "").strip().lower() != "skip":
        await message.answer("📸 Please upload a screenshot or tap <b>Skip For Now</b>.")
        return
    await _finish_direct_payment(message, state, db_user, services)


async def _finish_direct_payment(message: Message, state: FSMContext, db_user: dict, services: ServiceContainer, *, edit: bool = False) -> None:
    data = await state.get_data()
    txid = str(data.get("transaction_id") or "").strip()
    existing = await services.deposits.get_by_method_and_transaction_id(str(data.get("method_name") or ""), txid) if txid else None
    if existing:
        await _cancel_duplicate_pending_order(services, db_user, data, existing)
        await state.clear()
        await _show_duplicate_txid(
            message,
            db_user,
            existing,
            transaction_id=txid,
            method=str(data.get("method_name") or ""),
            flow="direct_purchase",
        )
        return
    await state.clear()
    target = await _animate_payment_submission(message, edit=edit)
    try:
        order = None
        if data.get("direct_order_id"):
            row = await services.db.fetchrow(
                """
                SELECT o.*, p.name AS product_name, p.duration_days
                FROM orders o
                JOIN products p ON p.id = o.product_id
                WHERE o.id = $1
                  AND o.user_id = $2
                  AND o.payment_source = 'direct'
                  AND o.status IN ('pending', 'unpaid', 'awaiting_payment')
                """,
                int(data["direct_order_id"]),
                db_user["id"],
            )
            if row:
                order = dict(row)
        if order is None:
            order = await services.orders.create_pending_direct_order(
                user_id=db_user["id"],
                product_id=int(data["product_id"]),
                quantity=int(data["quantity"]),
                payment_method_name=str(data["method_name"]),
                order_source=str(data.get("order_source") or "normal"),
            )
        duplicate_context = dict(data)
        duplicate_context["direct_order_id"] = order["id"]
        try:
            topup = await services.deposits.create_pending(
                user_id=db_user["id"],
                amount=Decimal(str(data["total"])),
                payment_method_id=int(data["payment_method_id"]),
                transaction_id=str(data["transaction_id"]),
                screenshot_file_id=data.get("screenshot_file_id"),
                user_note="",
                purpose="order",
                order_id=order["id"],
            )
        except (DuplicateTransactionError, asyncpg.exceptions.UniqueViolationError) as exc:
            if await _show_duplicate_from_exception(target, state, db_user, services, duplicate_context, exc):
                return
            raise
    except DuplicateTransactionError as exc:
        await _cancel_duplicate_pending_order(services, db_user, data, exc.existing)
        await _show_duplicate_txid(
            target,
            db_user,
            exc.existing,
            transaction_id=str(data.get("transaction_id") or ""),
            method=str(data.get("method_name") or ""),
            flow="direct_purchase",
        )
        return
    except asyncpg.exceptions.UniqueViolationError as exc:
        if "topups_unique_pending_txid_idx" in str(exc):
            existing = await services.deposits.get_by_method_and_transaction_id(
                str(data.get("method_name") or ""),
                str(data.get("transaction_id") or ""),
            )
            if existing:
                await _cancel_duplicate_pending_order(services, db_user, data, existing)
            await _show_duplicate_txid(
                target,
                db_user,
                existing or _fallback_duplicate(str(data.get("method_name") or ""), str(data.get("transaction_id") or "")),
                transaction_id=str(data.get("transaction_id") or ""),
                method=str(data.get("method_name") or ""),
                flow="direct_purchase",
            )
            return
        raise
    except (ValueError, InvalidOperation) as exc:
        if str(exc) == "PENDING_ORDER_LIMIT":
            await _edit_or_answer(
                target,
                "<b>⚠️ Pending Order Limit Reached</b>\n"
                f"{DIVIDER}\n\n"
                "You already have 2 active orders waiting for payment.\n\n"
                "Complete an existing order before creating a new one.",
                reply_markup=back_to_menu_keyboard(),
            )
            return
        await message.answer(f"❌ Direct payment request failed\n📌 Reason: {exc}")
        return
    await services.db.execute(
        """
        UPDATE orders
        SET status = 'waiting_review', updated_at = now()
        WHERE id = $1 AND status IN ('pending', 'unpaid', 'awaiting_payment')
        """,
        order["id"],
    )
    order["status"] = "waiting_review"
    text = await _payment_message(
        services,
        "bot.payment.direct_pending_text",
        order_id=f"ORD-{order['id']}",
        amount=f"{topup['amount']} {services.settings.currency}",
        currency=services.settings.currency,
        method=topup["method"],
        transaction_id=topup["transaction_id"],
        product=order.get("product_name", ""),
        duration=order.get("variant_name") or _duration_label(order.get("duration_days")),
    )
    await _edit_or_answer(target, text, reply_markup=payment_submitted_keyboard())
    asyncio.create_task(
        run_background(
            _notify_direct_payment_admins(message, services, db_user, topup, order),
            logger,
            "direct_payment_admin_notify",
        )
    )


async def _notify_direct_payment_admins(message: Message, services: ServiceContainer, db_user: dict, topup: dict, order: dict) -> None:
    text = (
        "<b>🛒 Pending Direct Payment Order</b>\n\n"
        f"🆔 Payment ID: <code>{topup['id']}</code>\n"
        f"🧾 Order ID: <code>{order['id']}</code>\n"
        f"👤 User: <code>{db_user['telegram_id']}</code> @{html.escape(db_user.get('username') or '-')}\n"
        f"📦 Product: <b>{html.escape(order['product_name'])}</b>\n"
        f"🔢 Quantity: <b>{order['quantity']}</b>\n"
        f"💵 USD Amount: <b>{topup['amount']} {services.settings.currency}</b>\n"
        f"💱 Payable: <b>{topup.get('payment_amount', topup['amount'])} {html.escape(str(topup.get('payment_currency') or services.settings.currency))}</b>\n"
        f"🏦 Method: {html.escape(topup['method'])}\n"
        f"🧾 Transaction ID: <code>{html.escape(topup['transaction_id'])}</code>"
    )
    for admin_id in services.settings.admin_ids:
        try:
            if topup.get("screenshot_file_id"):
                await message.bot.send_photo(admin_id, topup["screenshot_file_id"], caption=text, reply_markup=admin_deposit_keyboard(topup["id"]))
            else:
                await message.bot.send_message(admin_id, text, reply_markup=admin_deposit_keyboard(topup["id"]))
        except Exception:
            continue


async def _send_purchase_success(target: Message, order: dict, services: ServiceContainer, *, direct: bool = False, edit: bool = False) -> None:
    if order.get("ranger_refunded"):
        text = (
            "❌ <b>Ranger থেকে অর্ডার সম্পন্ন করা যায়নি</b>\n\n"
            f"Order ID: <code>{order.get('id')}</code>\n"
            "তোমার Account Balance স্বয়ংক্রিয়ভাবে ফেরত দেওয়া হয়েছে। পরে আবার চেষ্টা করতে পারবে।"
        )
        if edit:
            await _edit_or_answer(target, text, reply_markup=back_to_menu_keyboard())
        else:
            await target.answer(text, reply_markup=back_to_menu_keyboard())
        return
    if order.get("ranger_pending") or (order.get("ranger_status") in {"pending", "uncertain", "partial", "failed"} and order.get("status") != "completed"):
        text = (
            "⏳ <b>অর্ডার গ্রহণ করা হয়েছে</b>\n\n"
            f"Order ID: <code>{order.get('id')}</code>\n"
            "Ranger API থেকে কী নিশ্চিত হওয়া এখনো বাকি। একই অর্ডার পুনরায় তৈরি করবেন না। "
            "অ্যাডমিন যাচাই করে আপডেট দেবেন।"
        )
        if edit:
            await _edit_or_answer(target, text, reply_markup=back_to_menu_keyboard())
        else:
            await target.answer(text, reply_markup=back_to_menu_keyboard())
        return
    schedule_stock_out_admin_notification(target.bot, services.settings, order.get("stock_out_event"))
    is_reseller = str(order.get("order_source") or "normal") == "reseller"
    if is_reseller:
        text = reseller_order_success_text(
            product_name=order["product_name"],
            duration_days=order.get("duration_days"),
            variant_name=order.get("variant_name"),
            quantity=int(order.get("quantity") or 1),
            delivered_payload=order.get("delivered_payload"),
        )
        markup = reseller_purchase_success_keyboard()
    else:
        text = purchase_success_text(
            product_name=order["product_name"],
            duration_days=order.get("duration_days"),
            quantity=int(order.get("quantity") or 1),
            total_paid=order["total_amount"],
            variant_name=order.get("variant_name"),
            delivered_payload=order.get("delivered_payload"),
            payment_source="direct" if direct else "balance",
            new_balance=order.get("new_balance"),
            payment_method=order.get("payment_method"),
            transaction_id=order.get("transaction_id"),
        )
        markup = purchase_success_keyboard()
    if edit:
        await _edit_or_answer(target, text, reply_markup=markup)
    else:
        await target.answer(text, reply_markup=markup)
    reward = order.get("referral_reward")
    if reward:
        try:
            await target.bot.send_message(
                reward["telegram_id"],
                "<b>🎁 Referral Bonus Received</b>\n\n"
                f"💰 Amount Added: <b>{reward['bonus']} {services.settings.currency}</b>",
            )
        except Exception:
            pass


@router.message(CheckoutStates.coupon)
async def buy_with_coupon(message: Message, state: FSMContext, db_user: dict, services: ServiceContainer) -> None:
    data = await state.get_data()
    await state.clear()
    product_id = data.get("product_id")
    if not product_id or not message.text:
        await message.answer("❌ Checkout expired. Please open the product again.")
        return
    try:
        order = await services.orders.buy_product(
            db_user["id"],
            int(product_id),
            quantity=int(data.get("quantity") or 1),
            coupon_code=message.text,
            order_source=str(data.get("order_source") or "normal"),
            expected_subtotal=(
                Decimal(str(data["total"])) if data.get("order_source") == "reseller" else None
            ),
        )
    except ValueError as exc:
        if str(exc) == "OUT_OF_STOCK":
            await message.answer("❌ Not enough stock available.\nPlease try a lower quantity or contact support.")
        elif _is_reseller_access_error(exc):
            await message.answer(
                "<b>⚠️ Reseller Purchase Unavailable</b>\n\n"
                "Your reseller access or this reseller price is no longer active.",
                reply_markup=back_to_menu_keyboard(),
            )
        else:
            await message.answer(f"❌ Checkout failed\n📌 Reason: {exc}")
        return
    await _send_purchase_success(message, order, services)
