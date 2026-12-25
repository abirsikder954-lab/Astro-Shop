from __future__ import annotations

import asyncio
import html
from decimal import Decimal

from aiogram import Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery

from app.bot.callbacks import ResellerCallback
from app.bot.keyboards import (
    reseller_checkout_keyboard,
    reseller_dashboard_keyboard,
    reseller_orders_keyboard,
    reseller_product_plans_keyboard,
    reseller_products_keyboard,
)
from app.bot.messages import duration_label, money
from app.bot.states import CheckoutStates
from app.bot.telegram import safe_edit_or_answer
from app.services.container import ServiceContainer

router = Router(name="reseller")
DIVIDER = "━━━━━━━━━━━━━━━━━━━━"


async def _require_reseller(db_user: dict, services: ServiceContainer) -> bool:
    return await services.resellers.can_access_reseller_dashboard(db_user["id"])


async def _show_list(
    callback: CallbackQuery,
    db_user: dict,
    services: ServiceContainer,
    page: int,
) -> None:
    data = await services.resellers.product_page(db_user["id"], page=page)
    if not data["items"]:
        text = (
            "<b>📦 RESELLER PRODUCTS</b>\n"
            f"{DIVIDER}\n\n"
            "No reseller products are available right now."
        )
    else:
        page_label = f"\n\n<b>Page:</b> {data['page']} / {data['pages']}" if data["pages"] > 1 else ""
        text = (
            "<b>📦 RESELLER PRODUCTS</b>\n"
            f"{DIVIDER}\n\n"
            f"Select a product below.{page_label}"
        )
    await safe_edit_or_answer(
        callback.message,
        text,
        reply_markup=reseller_products_keyboard(data["items"], data["page"], data["pages"]),
    )


def _order_date(value: object) -> str:
    if hasattr(value, "strftime"):
        return value.strftime("%Y-%m-%d %H:%M")
    return str(value or "-")[:16]


def _order_status(value: object) -> str:
    normalized = str(value or "").casefold()
    if normalized in {"completed", "approved"}:
        return "✅ Completed"
    if normalized in {"rejected", "cancelled", "failed", "abandoned"}:
        return "❌ Failed / Cancelled"
    return "⏳ Pending"


def _safe_delivery(payload: object) -> str:
    value = str(payload or "").strip()
    if not value:
        return ""
    if len(value) > 300:
        value = value[:297] + "..."
    return f"\n🔑 <b>Delivered:</b> <code>{html.escape(value)}</code>"


def _plans_text(plans: list[dict]) -> str:
    product_name = html.escape(str(plans[0]["name"]))
    lines = [
        f"<b>🛒 {product_name.upper()}</b>",
        DIVIDER,
        "",
        "<b>📊 STOCK & PRICING:</b>",
        "",
    ]
    for index, plan in enumerate(plans):
        branch = "└" if index == len(plans) - 1 else "├"
        child = " " if index == len(plans) - 1 else "│"
        package = plan.get("variant_name") or duration_label(plan.get("duration_days"))
        status = "✅ In Stock" if int(plan.get("stock_count") or 0) > 0 else "❌ Out of Stock"
        lines.extend(
            [
                f"{branch} ⏱️ <b>{html.escape(str(package))}</b>",
                f"{child} ├ <b>{status}</b>",
                f"{child} └ 💰 <b>${money(plan.get('price'))}</b>",
                "",
            ]
        )
    lines.extend([DIVIDER, "", "🎯 <b>SELECT YOUR PLAN:</b>"])
    return "\n".join(lines).rstrip()


async def _show_dashboard(callback: CallbackQuery, db_user: dict, services: ServiceContainer) -> None:
    data = await services.resellers.dashboard_summary(db_user["id"])
    name = data.get("first_name") or data.get("username") or "Customer"
    text = (
        "<b>📊 ━━ RESELLER DASHBOARD ━━</b>\n\n"
        f"👤 <b>Name:</b> {html.escape(str(name))}\n"
        f"🆔 <b>User ID:</b> <code>{data.get('telegram_id') or data.get('user_id')}</code>\n"
        f"💰 <b>Balance:</b> <b>${money(data.get('balance'))}</b>\n\n"
        "<b>📊 ALL TIME STATS</b>\n"
        f"├ 🛒 <b>Total Orders:</b> {int(data.get('all_time_order_count') or 0)}\n"
        f"├ 💵 <b>Total Purchase:</b> ${money(data.get('all_time_purchase_total'))}\n"
        f"└ 💎 <b>Special Prices:</b> {int(data.get('active_reseller_price_count') or 0)} variants\n\n"
        "<b>📅 THIS MONTH</b>\n"
        f"├ 🛒 <b>Orders:</b> {int(data.get('monthly_order_count') or 0)}\n"
        f"└ 💵 <b>Purchase:</b> ${money(data.get('monthly_purchase_total'))}\n\n"
        "<b>🎁 RESELLER BENEFITS</b>\n"
        "├ 💎 Special reseller prices\n"
        "├ 🏷 Exclusive discounts\n"
        "└ ⚡ Priority support\n\n"
        "💡 <b>Shop now to enjoy your reseller prices!</b>"
    )
    await safe_edit_or_answer(callback.message, text, reply_markup=reseller_dashboard_keyboard())


async def _show_orders(callback: CallbackQuery, db_user: dict, services: ServiceContainer, page: int) -> None:
    data = await services.resellers.orders_page(db_user["id"], page=page)
    if not data["items"]:
        text = (
            "<b>📦 My Reseller Orders</b>\n"
            f"{DIVIDER}\n\n"
            "📦 No reseller orders yet.\n"
            "Use 🛒 Shop Now to start buying with reseller prices."
        )
    else:
        cards = []
        for order in data["items"]:
            package = order.get("variant_name") or duration_label(order.get("duration_days"))
            delivery = (
                _safe_delivery(order.get("delivered_payload"))
                if str(order.get("status") or "").casefold() in {"completed", "approved"}
                else ""
            )
            cards.append(
                f"<b>#{order['id']}</b>\n"
                f"🎮 <b>Game:</b> {html.escape(str(order['product_name']))}\n"
                f"⏳ <b>Duration:</b> {html.escape(str(package))}\n"
                f"💵 <b>Price:</b> ${money(order['total_amount'])}\n"
                f"📌 <b>Status:</b> {_order_status(order['status'])}\n"
                f"🕒 <b>Date:</b> {_order_date(order['created_at'])}{delivery}"
            )
        text = (
            "<b>📦 My Reseller Orders</b>\n"
            f"{DIVIDER}\n\n"
            + f"\n\n{DIVIDER}\n\n".join(cards)
            + f"\n\n<b>Page:</b> {data['page']} / {data['pages']}"
        )
    await safe_edit_or_answer(
        callback.message,
        text,
        reply_markup=reseller_orders_keyboard(data["page"], data["pages"]),
    )


@router.callback_query(ResellerCallback.filter())
async def reseller_callback(
    callback: CallbackQuery,
    callback_data: ResellerCallback,
    state: FSMContext,
    db_user: dict,
    services: ServiceContainer,
) -> None:
    action = callback_data.action
    page = max(1, callback_data.page)
    if action == "soldout":
        if await _require_reseller(db_user, services):
            await callback.answer("❌ Out of Stock", show_alert=True)
        else:
            await callback.answer("Reseller dashboard is unavailable.", show_alert=True)
        return
    await callback.answer()
    if not await _require_reseller(db_user, services):
        await safe_edit_or_answer(callback.message, "<b>🔒 Reseller dashboard is unavailable.</b>")
        return
    if action == "dashboard":
        await state.clear()
        await _show_dashboard(callback, db_user, services)
        return
    if action == "list":
        await state.clear()
        await _show_list(callback, db_user, services, page)
        return
    if action == "orders":
        await state.clear()
        await _show_orders(callback, db_user, services, page)
        return
    if action in {"product", "detail"}:
        await state.clear()
        plans = await services.resellers.plans_for_product(db_user["id"], callback_data.id)
        if not plans:
            await safe_edit_or_answer(callback.message, "<b>⚠️ Reseller product unavailable.</b>")
            return
        await safe_edit_or_answer(
            callback.message,
            _plans_text(plans),
            reply_markup=reseller_product_plans_keyboard(plans, callback_data.id, page),
        )
        return
    if action != "buy":
        await safe_edit_or_answer(callback.message, "<b>🔒 Access denied.</b>")
        return
    product = await services.resellers.product(db_user["id"], callback_data.id)
    if not product:
        await safe_edit_or_answer(callback.message, "<b>⚠️ Reseller product unavailable.</b>")
        return
    in_stock = int(product.get("stock_count") or 0) > 0
    package = product.get("variant_name") or duration_label(product.get("duration_days"))
    if not in_stock:
        await callback.answer("❌ Out of Stock", show_alert=True)
        return
    methods, stars_config = await asyncio.gather(
        services.payments.active(),
        services.stars.config(),
    )
    total = money(product["price"])
    await state.set_state(CheckoutStates.payment)
    await state.update_data(
        product_id=product["id"],
        quantity=1,
        total=str(total),
        order_source="reseller",
        reseller_page=page,
    )
    text = (
        "<b>💳 SELECT PAYMENT METHOD</b>\n"
        f"{DIVIDER}\n\n"
        f"📦 <b>Product:</b> <b>{html.escape(str(product['name']))}</b>\n"
        f"⏳ <b>Package:</b> <b>{html.escape(str(package))}</b>\n"
        f"💰 <b>Reseller Price:</b> <b>${total}</b>\n\n"
        f"💵 <b>Your Balance:</b> <b>${money(db_user['balance'])}</b>\n\n"
        "<b>Choose a payment method below.</b>"
    )
    await safe_edit_or_answer(
        callback.message,
        text,
        reply_markup=reseller_checkout_keyboard(
            product["id"],
            methods,
            Decimal(str(total)),
            page,
            stars_enabled=bool(stars_config["enabled"]),
        ),
    )
