from __future__ import annotations

import asyncio
import html
import json
from decimal import Decimal, InvalidOperation

from aiogram import Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from app.bot.callbacks import AdminMenuCallback
from app.bot.keyboards import (
    admin_back_keyboard,
    admin_broadcast_confirm_keyboard,
    admin_broadcast_progress_keyboard,
    admin_maintenance_keyboard,
    admin_menu_keyboard,
    admin_orders_keyboard,
    admin_product_detail_keyboard,
    admin_products_keyboard,
    admin_reseller_custom_delete_confirm_keyboard,
    admin_reseller_custom_menu_keyboard,
    admin_reseller_custom_prices_keyboard,
    admin_reseller_custom_products_keyboard,
    admin_reseller_keyboard,
    admin_reseller_price_products_keyboard,
    admin_reseller_prices_keyboard,
    admin_reseller_remove_confirm_keyboard,
    admin_reseller_users_keyboard,
    admin_stock_keyboard,
)
from app.bot.messages import duration_label, money
from app.bot.states import AdminStates
from app.bot.telegram import safe_edit_or_answer
from app.services.container import ServiceContainer

router = Router(name="telegram_admin")
DIVIDER = "━━━━━━━━━━━━━━━━━━━━"


def _is_admin(user_id: int | None, services: ServiceContainer) -> bool:
    return user_id is not None and user_id in services.settings.admin_ids


async def _deny_callback(callback: CallbackQuery) -> None:
    await callback.answer("🔒 Access denied.", show_alert=True)


async def _log_admin_action(
    services: ServiceContainer,
    telegram_id: int,
    action: str,
    target_type: str | None = None,
    target_id: int | None = None,
    metadata: dict | None = None,
) -> None:
    await services.db.execute(
        """
        INSERT INTO admin_logs (admin_id, action, target_type, target_id, metadata)
        VALUES ($1, $2, $3, $4, $5::jsonb)
        """,
        telegram_id,
        action,
        target_type,
        target_id,
        json.dumps(metadata or {}),
    )


async def _overview(services: ServiceContainer) -> dict:
    key = services.cache.key("admin", "overview")
    cached = await services.cache.get_json(key)
    if cached is not None:
        return cached
    row = await services.db.fetchrow(
        """
        SELECT
          (SELECT COUNT(*)::int FROM users) AS total_users,
          (SELECT COUNT(*)::int FROM orders WHERE deleted_at IS NULL) AS total_orders,
          (SELECT COUNT(*)::int FROM orders WHERE created_at >= CURRENT_DATE AND deleted_at IS NULL) AS today_orders,
          (SELECT COUNT(*)::int FROM orders WHERE status IN ('pending','unpaid','pending_payment','awaiting_payment','waiting_review')) AS pending_orders,
          (SELECT COUNT(*)::int FROM orders WHERE status = 'completed') AS completed_orders,
          (SELECT COALESCE(SUM(total_amount),0) FROM orders WHERE status = 'completed' AND completed_at >= CURRENT_DATE) AS today_revenue,
          (SELECT COALESCE(SUM(total_amount),0) FROM orders WHERE status = 'completed' AND completed_at >= CURRENT_DATE - INTERVAL '6 days') AS week_revenue,
          (SELECT COALESCE(SUM(total_amount),0) FROM orders WHERE status = 'completed') AS total_revenue,
          (SELECT COUNT(*)::int FROM stock_items WHERE status = 'available') AS available_stock,
          (
            SELECT COUNT(*)::int FROM (
              SELECT p.id
              FROM products p
              LEFT JOIN stock_items s ON s.product_id = p.id AND s.status = 'available'
              WHERE p.is_active
              GROUP BY p.id, p.low_stock_threshold
              HAVING COUNT(s.id) <= p.low_stock_threshold
            ) low
          ) AS low_stock_products
        """
    )
    result = dict(row)
    await services.cache.set_json(key, result, ttl=15)
    return result


async def _show_admin_menu(target: Message) -> None:
    await safe_edit_or_answer(
        target,
        "<b>🛡 ASTRO SHOP ADMIN MENU</b>\n"
        f"{DIVIDER}\n\n"
        "Select an administrative option below.",
        reply_markup=admin_menu_keyboard(),
    )


def _maintenance_text(enabled: bool) -> str:
    return (
        f"<b>⚙️ MAINTENANCE MODE</b>\n{DIVIDER}\n\n"
        f"<b>Current status:</b> {'🟢 ON' if enabled else '🔴 OFF'}\n\n"
        "When enabled, normal users see the maintenance message and store/payment actions are blocked.\n"
        "Admins and owners remain allowed."
    )


def _broadcast_progress_text(log: dict | None) -> str:
    if not log:
        return f"<b>📢 BROADCAST</b>\n{DIVIDER}\n\nBroadcast job not found."
    total = int(log.get("total") or 0)
    delivered = int(log.get("sent") or 0)
    failed = int(log.get("failed") or 0)
    blocked = int(log.get("blocked") or 0)
    status = html.escape(str(log.get("status") or "queued").title())
    if status == "Finished":
        return (
            f"<b>✅ Broadcast Completed</b>\n{DIVIDER}\n\n"
            f"<b>Total:</b> {total}\n"
            f"<b>Delivered:</b> {delivered}\n"
            f"<b>Failed:</b> {failed}\n"
            f"<b>Blocked:</b> {blocked}"
        )
    return (
        f"<b>📢 Broadcast Running</b>\n{DIVIDER}\n\n"
        f"<b>Status:</b> {status}\n"
        f"<b>Total:</b> {total}\n"
        f"<b>Delivered:</b> {delivered}\n"
        f"<b>Failed:</b> {failed}\n"
        f"<b>Blocked:</b> {blocked}"
    )


@router.message(Command("admin"))
async def admin_command(message: Message, state: FSMContext, services: ServiceContainer) -> None:
    if not _is_admin(message.from_user.id if message.from_user else None, services):
        await message.answer("🔒 Access denied.")
        return
    await state.clear()
    await message.answer(
        "<b>🛡 ASTRO SHOP ADMIN MENU</b>\n"
        f"{DIVIDER}\n\n"
        "Select an administrative option below.",
        reply_markup=admin_menu_keyboard(),
    )


async def _product_page(services: ServiceContainer, page: int, search: str = "") -> dict:
    page = max(1, page)
    page_size = 8
    total_value, rows = await asyncio.gather(
        services.db.fetchval(
            "SELECT COUNT(*)::int FROM products WHERE $1::text = '' OR name ILIKE '%' || $1 || '%' OR slug ILIKE '%' || $1 || '%'",
            search,
        ),
        services.db.fetch(
            """
            SELECT p.id, p.name, p.variant_name, p.duration_days, p.price, p.is_active,
                   COUNT(s.id) FILTER (WHERE s.status = 'available')::int AS available_stock,
                   COUNT(s.id) FILTER (WHERE s.status = 'reserved')::int AS reserved_stock,
                   COUNT(s.id) FILTER (WHERE s.status = 'sold')::int AS sold_stock
            FROM products p
            LEFT JOIN stock_items s ON s.product_id = p.id
            WHERE $1::text = '' OR p.name ILIKE '%' || $1 || '%' OR p.slug ILIKE '%' || $1 || '%'
            GROUP BY p.id
            ORDER BY p.name, p.sort_order, p.duration_days, p.id
            LIMIT $2 OFFSET $3
            """,
            search,
            page_size,
            (page - 1) * page_size,
        ),
    )
    total = int(total_value or 0)
    return {"items": [dict(row) for row in rows], "page": page, "pages": max(1, (total + page_size - 1) // page_size)}


async def _show_products(target: Message, services: ServiceContainer, page: int, *, stock_mode: bool = False, search: str = "") -> None:
    data = await _product_page(services, page, search)
    title = "📥 SELECT PRODUCT / VARIANT" if stock_mode else "📦 MANAGE PRODUCTS"
    text = f"<b>{title}</b>\n{DIVIDER}\n\nSelect a product below.\n\n<b>Page:</b> {data['page']} / {data['pages']}"
    await safe_edit_or_answer(
        target,
        text,
        reply_markup=admin_products_keyboard(data["items"], data["page"], data["pages"], stock_mode=stock_mode),
    )


async def _show_product_detail(target: Message, services: ServiceContainer, product_id: int, page: int) -> None:
    row = await services.db.fetchrow(
        """
        SELECT p.*,
               COUNT(s.id) FILTER (WHERE s.status = 'available')::int AS available_stock,
               COUNT(s.id) FILTER (WHERE s.status = 'reserved')::int AS reserved_stock,
               COUNT(s.id) FILTER (WHERE s.status = 'sold')::int AS sold_stock
        FROM products p LEFT JOIN stock_items s ON s.product_id = p.id
        WHERE p.id = $1 GROUP BY p.id
        """,
        product_id,
    )
    if not row:
        await safe_edit_or_answer(target, "<b>❌ Product not found.</b>", reply_markup=admin_back_keyboard("products"))
        return
    product = dict(row)
    text = (
        "<b>📦 PRODUCT DETAILS</b>\n"
        f"{DIVIDER}\n\n"
        f"📦 <b>Name:</b> {html.escape(product['name'])}\n"
        f"🧩 <b>Variant:</b> {html.escape(str(product.get('variant_name') or duration_label(product.get('duration_days'))))}\n"
        f"💰 <b>Price:</b> ${money(product['price'])}\n"
        f"📌 <b>Status:</b> {'🟢 Enabled' if product['is_active'] else '🔴 Disabled'}\n"
        f"✅ <b>Available:</b> {product['available_stock']}\n"
        f"⏳ <b>Reserved:</b> {product['reserved_stock']}\n"
        f"🧾 <b>Sold:</b> {product['sold_stock']}"
    )
    await safe_edit_or_answer(target, text, reply_markup=admin_product_detail_keyboard(product, page))


async def _show_stock(target: Message, services: ServiceContainer, product_id: int, page: int) -> None:
    product = await services.db.fetchrow("SELECT id, name, variant_name, duration_days FROM products WHERE id = $1", product_id)
    if not product:
        await safe_edit_or_answer(target, "❌ Product not found.", reply_markup=admin_back_keyboard("stock_products"))
        return
    counts = await services.products.stock_counts(product_id)
    stock = await services.products.stock_page(product_id, page=page, page_size=5)
    lines = []
    for item in stock["items"]:
        payload = str(item["payload"])
        display_payload = payload if len(payload) <= 500 else payload[:497] + "..."
        lines.append(
            f"<b>#{item['id']}</b> — {html.escape(str(item['status']))}\n"
            f"<code>{html.escape(display_payload)}</code>"
        )
    variant = product["variant_name"] or duration_label(product["duration_days"])
    text = (
        "<b>📥 STOCK MANAGEMENT</b>\n"
        f"{DIVIDER}\n\n"
        f"📦 <b>Product:</b> {html.escape(str(product['name']))}\n"
        f"🧩 <b>Variant:</b> {html.escape(str(variant))}\n\n"
        f"📊 <b>Total:</b> {counts['total']}\n"
        f"✅ <b>Available:</b> {counts['available']}\n"
        f"⏳ <b>Reserved:</b> {counts['reserved']}\n"
        f"🧾 <b>Sold:</b> {counts['sold']}\n\n"
        + (f"{DIVIDER}\n\n" + "\n\n".join(lines) if lines else "No stock items found.")
    )
    await safe_edit_or_answer(
        target,
        text,
        reply_markup=admin_stock_keyboard(product_id, stock["items"], stock["page"], stock["pages"]),
    )


async def _orders_page(services: ServiceContainer, page: int) -> dict:
    page = max(1, page)
    size = 8
    total_value, rows = await asyncio.gather(
        services.db.fetchval(
            """
            SELECT COUNT(*)::int
            FROM orders
            WHERE deleted_at IS NULL
              AND status IN ('completed', 'paid', 'approved')
            """
        ),
        services.db.fetch(
            """
            SELECT o.id, o.status, o.total_amount, o.created_at, o.order_source,
                   p.name AS product_name, u.telegram_id, u.username,
                   u.first_name, u.last_name
            FROM orders o
            JOIN products p ON p.id = o.product_id
            JOIN users u ON u.id = o.user_id
            WHERE o.deleted_at IS NULL
              AND o.status IN ('completed', 'paid', 'approved')
            ORDER BY o.created_at DESC
            LIMIT $1 OFFSET $2
            """,
            size,
            (page - 1) * size,
        ),
    )
    total = int(total_value or 0)
    return {"items": [dict(row) for row in rows], "page": page, "pages": max(1, (total + size - 1) // size)}


@router.callback_query(AdminMenuCallback.filter())
async def admin_callback(
    callback: CallbackQuery,
    callback_data: AdminMenuCallback,
    state: FSMContext,
    services: ServiceContainer,
) -> None:
    if not _is_admin(callback.from_user.id if callback.from_user else None, services):
        await _deny_callback(callback)
        return
    await callback.answer()
    action = callback_data.action
    page = max(1, callback_data.page)
    if action not in {
        "add_stock",
        "product_search",
        "order_search",
        "reseller_add",
        "reseller_price_set",
        "reseller_custom_product",
        "reseller_custom_products",
        "broadcast_confirm",
    }:
        await state.clear()
    if action == "menu":
        await state.clear()
        await _show_admin_menu(callback.message)
        return
    if action == "overview":
        data = await _overview(services)
        text = (
            "<b>📊 ADMIN OVERVIEW</b>\n"
            f"{DIVIDER}\n\n"
            f"👥 <b>Total Users:</b> {data['total_users']}\n"
            f"🧾 <b>Total Orders:</b> {data['total_orders']}\n"
            f"📅 <b>Today Orders:</b> {data['today_orders']}\n"
            f"⏳ <b>Pending Orders:</b> {data['pending_orders']}\n"
            f"✅ <b>Completed Orders:</b> {data['completed_orders']}\n\n"
            f"💰 <b>Today Revenue:</b> ${money(data['today_revenue'])}\n"
            f"📈 <b>7-Day Revenue:</b> ${money(data['week_revenue'])}\n"
            f"💎 <b>Total Revenue:</b> ${money(data['total_revenue'])}\n\n"
            f"📦 <b>Available Stock:</b> {data['available_stock']}\n"
            f"⚠️ <b>Low Stock Products:</b> {data['low_stock_products']}"
        )
        await safe_edit_or_answer(callback.message, text, reply_markup=admin_back_keyboard())
        return
    if action in {"products", "stock_products"}:
        await _show_products(callback.message, services, page, stock_mode=action == "stock_products")
        return
    if action == "product_search":
        await state.set_state(AdminStates.product_search)
        await safe_edit_or_answer(
            callback.message,
            "<b>🔎 SEARCH PRODUCT</b>\n\nSend a product name or slug.",
            reply_markup=admin_back_keyboard("products"),
        )
        return
    if action == "product":
        await _show_product_detail(callback.message, services, callback_data.id, page)
        return
    if action == "toggle_product":
        await services.db.execute("UPDATE products SET is_active = NOT is_active, updated_at = now() WHERE id = $1", callback_data.id)
        await services.products._invalidate_products()
        await _log_admin_action(services, callback.from_user.id, "telegram_toggle_product", "product", callback_data.id)
        await _show_product_detail(callback.message, services, callback_data.id, page)
        return
    if action in {"stock_product", "stock_page"}:
        await _show_stock(callback.message, services, callback_data.id, page)
        return
    if action == "add_stock":
        await state.set_state(AdminStates.stock_input)
        await state.update_data(admin_stock_product_id=callback_data.id, admin_stock_page=page)
        await safe_edit_or_answer(
            callback.message,
            "<b>📥 ADD STOCK</b>\n"
            f"{DIVIDER}\n\n"
            "Send one stock item or multiple items, one per line.\n\n"
            "Send /cancel to stop.",
            reply_markup=admin_back_keyboard("stock_product", id=callback_data.id, page=page),
        )
        return
    if action == "delete_stock":
        row = await services.db.fetchrow("SELECT id, product_id, status FROM stock_items WHERE id = $1", callback_data.id)
        if not row or row["status"] != "available":
            await safe_edit_or_answer(
                callback.message,
                "<b>⚠️ Only available stock can be deleted.</b>",
                reply_markup=admin_back_keyboard("stock_products"),
            )
            return
        await services.products.delete_unused_stock_item(row["id"])
        await _log_admin_action(
            services,
            callback.from_user.id,
            "telegram_delete_unused_stock",
            "stock_item",
            row["id"],
            {"product_id": row["product_id"]},
        )
        await _show_stock(callback.message, services, row["product_id"], page)
        return
    if action == "revenue":
        key = services.cache.key("admin", "revenue")
        data = await services.cache.get_json(key)
        if data is None:
            summary, top = await asyncio.gather(
                services.db.fetchrow(
                    """
                    SELECT
                      COALESCE(SUM(total_amount) FILTER (WHERE status='completed' AND completed_at >= CURRENT_DATE),0) AS today,
                      COALESCE(SUM(total_amount) FILTER (WHERE status='completed' AND completed_at >= CURRENT_DATE-INTERVAL '6 days'),0) AS week,
                      COALESCE(SUM(total_amount) FILTER (WHERE status='completed'),0) AS total,
                      COALESCE(SUM(total_amount) FILTER (WHERE status IN ('pending','unpaid','pending_payment','awaiting_payment','waiting_review')),0) AS pending
                    FROM orders
                    """
                ),
                services.db.fetch(
                    """
                    SELECT p.name, COUNT(*)::int AS sales, COALESCE(SUM(o.total_amount),0) AS revenue
                    FROM orders o JOIN products p ON p.id=o.product_id
                    WHERE o.status='completed'
                    GROUP BY p.name ORDER BY revenue DESC LIMIT 5
                    """
                ),
            )
            data = {"summary": dict(summary), "top": [dict(row) for row in top]}
            await services.cache.set_json(key, data, ttl=20)
        top_lines = "\n".join(
            f"├ {html.escape(item['name'])}: {item['sales']} sales / ${money(item['revenue'])}" for item in data["top"]
        ) or "└ No completed sales"
        s = data["summary"]
        text = (
            "<b>💰 REVENUE & SALES</b>\n"
            f"{DIVIDER}\n\n"
            f"📅 <b>Today:</b> ${money(s['today'])}\n"
            f"📈 <b>Last 7 Days:</b> ${money(s['week'])}\n"
            f"💎 <b>Total:</b> ${money(s['total'])}\n"
            f"⏳ <b>Pending Amount:</b> ${money(s['pending'])}\n\n"
            f"<b>Top Products</b>\n{top_lines}"
        )
        await safe_edit_or_answer(callback.message, text, reply_markup=admin_back_keyboard())
        return
    if action == "orders":
        data = await _orders_page(services, page)
        order_lines = "\n".join(
            f"🧾 <b>#{item['id']}</b> | {html.escape(str(item['product_name']))} | "
            f"{money(item['total_amount'])} {services.settings.currency} | "
            f"<b>{html.escape(str(item['status']))}</b>"
            for item in data["items"]
        ) or "No completed orders found."
        await safe_edit_or_answer(
            callback.message,
            f"<b>📋 COMPLETED ORDERS</b>\n{DIVIDER}\n\n{order_lines}\n\n"
            f"<b>Page:</b> {page} / {data['pages']}",
            reply_markup=admin_orders_keyboard(data["items"], page, data["pages"]),
        )
        return
    if action == "order":
        row = await services.db.fetchrow(
            """
            SELECT o.*, p.name AS product_name, p.variant_name, p.duration_days,
                   u.telegram_id, u.username, u.first_name, u.last_name
            FROM orders o JOIN products p ON p.id=o.product_id JOIN users u ON u.id=o.user_id
            WHERE o.id=$1
            """,
            callback_data.id,
        )
        if not row:
            await safe_edit_or_answer(callback.message, "<b>❌ Order not found.</b>", reply_markup=admin_back_keyboard("orders"))
            return
        order = dict(row)
        username = f"@{str(order['username']).lstrip('@')}" if order.get("username") else "No username"
        display_name = " ".join(
            part.strip()
            for part in (str(order.get("first_name") or ""), str(order.get("last_name") or ""))
            if part.strip()
        ) or "Not provided"
        text = (
            f"<b>🧾 ORDER #{order['id']}</b>\n{DIVIDER}\n\n"
            f"📦 <b>Product:</b> {html.escape(order['product_name'])}\n"
            f"🧩 <b>Variant:</b> {html.escape(str(order.get('variant_name') or duration_label(order.get('duration_days'))))}\n"
            f"👤 <b>User:</b> {html.escape(username)}\n"
            f"📝 <b>Name:</b> {html.escape(display_name)}\n"
            f"🆔 <b>User ID:</b> <code>{order['telegram_id']}</code>\n"
            f"💰 <b>Amount:</b> ${money(order['total_amount'])}\n"
            f"💳 <b>Payment:</b> {html.escape(str(order.get('payment_method') or order.get('payment_source') or '-'))}\n"
            f"📌 <b>Status:</b> {html.escape(order['status'])}\n"
            f"🤝 <b>Source:</b> {html.escape(str(order.get('order_source') or 'normal').title())}"
        )
        await safe_edit_or_answer(callback.message, text, reply_markup=admin_back_keyboard("orders", page=page))
        return
    if action == "order_search":
        await state.set_state(AdminStates.order_search)
        await safe_edit_or_answer(
            callback.message,
            "<b>🔎 SEARCH COMPLETED ORDER</b>\n\nSend an order ID or Telegram user ID.",
            reply_markup=admin_back_keyboard("orders"),
        )
        return
    if action == "resellers":
        enabled = await services.resellers.enabled()
        text = (
            f"<b>🤝 RESELLER MANAGEMENT</b>\n{DIVIDER}\n\n"
            f"🌐 <b>Global Public Access:</b> {'🟢 Enabled' if enabled else '🔴 Disabled'}\n\n"
            "Manually enabled resellers keep access while Global is OFF."
        )
        await safe_edit_or_answer(callback.message, text, reply_markup=admin_reseller_keyboard(enabled))
        return
    if action == "reseller_toggle":
        await services.resellers.set_enabled(not await services.resellers.enabled())
        await _log_admin_action(services, callback.from_user.id, "telegram_toggle_reseller_dashboard", "settings")
        enabled = await services.resellers.enabled()
        await safe_edit_or_answer(
            callback.message,
            f"<b>🤝 RESELLER MANAGEMENT</b>\n{DIVIDER}\n\n"
            f"🌐 <b>Global Public Access:</b> {'🟢 Enabled' if enabled else '🔴 Disabled'}\n\n"
            "Manually enabled resellers keep access while Global is OFF.",
            reply_markup=admin_reseller_keyboard(enabled),
        )
        return
    if action == "reseller_add":
        await state.set_state(AdminStates.reseller_user)
        await safe_edit_or_answer(callback.message, "<b>➕ ADD RESELLER</b>\n\nSend the Telegram ID or internal user ID.", reply_markup=admin_back_keyboard("resellers"))
        return
    if action in {"reseller_users", "reseller_ban_list", "reseller_unban_list"}:
        banned_filter = True if action == "reseller_unban_list" else False if action == "reseller_ban_list" else None
        data = await services.resellers.users_page(page, banned=banned_filter)
        lines = "\n".join(
            f"├ <code>{item['telegram_id']}</code> @{html.escape(item.get('username') or '-')} — "
            f"{'🟢 Enabled' if item['is_active'] else '🔴 Disabled'} / "
            f"{'🚫 Banned' if item.get('is_banned') else '✅ Allowed'}"
            for item in data["items"]
        ) or "No reseller users configured."
        await safe_edit_or_answer(
            callback.message,
            f"<b>👤 RESELLER USERS</b>\n{DIVIDER}\n\n{lines}",
            reply_markup=admin_reseller_users_keyboard(data["items"], page, data["pages"], action),
        )
        return
    if action in {
        "reseller_user_toggle",
        "reseller_user_enable",
        "reseller_user_disable",
        "reseller_user_ban",
        "reseller_user_unban",
        "reseller_user_remove_confirm",
    }:
        if action == "reseller_user_toggle":
            updated = await services.resellers.toggle_user(callback_data.id)
        elif action == "reseller_user_enable":
            updated = await services.resellers.set_user_active(callback_data.id, True)
        elif action == "reseller_user_disable":
            updated = await services.resellers.set_user_active(callback_data.id, False)
        elif action == "reseller_user_remove_confirm":
            updated = await services.resellers.remove_user_access(callback_data.id)
        elif action == "reseller_user_ban":
            updated = await services.resellers.set_user_ban(callback_data.id, True, "Banned by Telegram admin")
        else:
            updated = await services.resellers.set_user_ban(callback_data.id, False)
        await _log_admin_action(
            services,
            callback.from_user.id,
            f"telegram_{action}",
            "reseller_user",
            callback_data.id,
            {"is_active": updated["is_active"], "is_banned": updated.get("is_banned", False)},
        )
        data = await services.resellers.users_page(page)
        await safe_edit_or_answer(
            callback.message,
            f"<b>👤 RESELLER USERS</b>\n{DIVIDER}\n\nStatus updated.",
            reply_markup=admin_reseller_users_keyboard(data["items"], page, data["pages"]),
        )
        return
    if action == "reseller_user_remove":
        await safe_edit_or_answer(
            callback.message,
            "<b>⚠️ REMOVE RESELLER USER</b>\n"
            f"{DIVIDER}\n\n"
            "Manual reseller access will be removed and custom reseller prices will be disabled.\n\n"
            "Existing orders and order history will remain unchanged.",
            reply_markup=admin_reseller_remove_confirm_keyboard(callback_data.id, page),
        )
        return
    if action == "reseller_price":
        data = await _product_page(services, page)
        await safe_edit_or_answer(
            callback.message,
            f"<b>💸 SET RESELLER PRICE</b>\n{DIVIDER}\n\nSelect a product or variant.",
            reply_markup=admin_reseller_price_products_keyboard(data["items"], page, data["pages"]),
        )
        return
    if action == "reseller_price_set":
        await state.set_state(AdminStates.reseller_price)
        await state.update_data(admin_reseller_product_id=callback_data.id)
        await safe_edit_or_answer(callback.message, "<b>💸 RESELLER PRICE</b>\n\nSend the reseller price in USD.", reply_markup=admin_back_keyboard("resellers"))
        return
    if action == "reseller_prices":
        data = await services.resellers.prices_page(page)
        lines = "\n".join(
            f"├ {html.escape(item['product_name'])} / {html.escape(str(item.get('variant_name') or duration_label(item.get('duration_days'))))}: ${money(item['reseller_price'])} — {'Enabled' if item['is_active'] else 'Disabled'}"
            for item in data["items"]
        ) or "No reseller prices configured."
        await safe_edit_or_answer(
            callback.message,
            f"<b>📋 RESELLER PRICES</b>\n{DIVIDER}\n\n{lines}",
            reply_markup=admin_reseller_prices_keyboard(data["items"], page, data["pages"]),
        )
        return
    if action == "reseller_price_toggle":
        updated = await services.resellers.toggle_price(callback_data.id)
        await _log_admin_action(
            services,
            callback.from_user.id,
            "telegram_toggle_reseller_price",
            "reseller_price",
            callback_data.id,
            {"is_active": updated["is_active"]},
        )
        data = await services.resellers.prices_page(page)
        await safe_edit_or_answer(
            callback.message,
            f"<b>📋 RESELLER PRICES</b>\n{DIVIDER}\n\nStatus updated.",
            reply_markup=admin_reseller_prices_keyboard(data["items"], page, data["pages"]),
        )
        return
    if action == "reseller_custom_menu":
        await safe_edit_or_answer(
            callback.message,
            f"<b>💎 RESELLER CUSTOM PRICES</b>\n{DIVIDER}\n\n"
            "Manage user-specific reseller package prices.",
            reply_markup=admin_reseller_custom_menu_keyboard(),
        )
        return
    if action == "reseller_custom_add":
        await state.set_state(AdminStates.reseller_custom_user)
        await safe_edit_or_answer(
            callback.message,
            "<b>➕ ADD CUSTOM PRICE</b>\n\nSend the reseller Telegram ID or internal user ID.",
            reply_markup=admin_back_keyboard("reseller_custom_menu"),
        )
        return
    if action == "reseller_custom_products":
        state_data = await state.get_data()
        if not state_data.get("admin_reseller_custom_user_id"):
            await state.clear()
            await safe_edit_or_answer(
                callback.message,
                "<b>⚠️ Custom price session expired.</b>",
                reply_markup=admin_reseller_custom_menu_keyboard(),
            )
            return
        data = await _product_page(services, page)
        await safe_edit_or_answer(
            callback.message,
            f"<b>💎 SELECT PRODUCT / VARIANT</b>\n{DIVIDER}\n\nSelect the package for this reseller.",
            reply_markup=admin_reseller_custom_products_keyboard(data["items"], page, data["pages"]),
        )
        return
    if action == "reseller_custom_product":
        state_data = await state.get_data()
        if not state_data.get("admin_reseller_custom_user_id"):
            await state.clear()
            await safe_edit_or_answer(
                callback.message,
                "<b>⚠️ Custom price session expired.</b>",
                reply_markup=admin_reseller_custom_menu_keyboard(),
            )
            return
        await state.set_state(AdminStates.reseller_custom_price)
        await state.update_data(admin_reseller_custom_product_id=callback_data.id, admin_reseller_custom_price_id=None)
        await safe_edit_or_answer(
            callback.message,
            "<b>💎 CUSTOM RESELLER PRICE</b>\n\nSend the custom price in USD.",
            reply_markup=admin_back_keyboard("reseller_custom_menu"),
        )
        return
    if action == "reseller_custom_prices":
        data = await services.resellers.custom_prices_page(page)
        lines = "\n".join(
            f"├ #{item['id']} <code>{item['telegram_id']}</code> / "
            f"{html.escape(item['product_name'])} / "
            f"{html.escape(str(item.get('variant_name') or duration_label(item.get('duration_days'))))}: "
            f"${money(item['custom_price'])} — {'Enabled' if item['is_active'] else 'Disabled'}"
            for item in data["items"]
        ) or "No reseller custom prices configured."
        await safe_edit_or_answer(
            callback.message,
            f"<b>📋 RESELLER CUSTOM PRICES</b>\n{DIVIDER}\n\n{lines}",
            reply_markup=admin_reseller_custom_prices_keyboard(data["items"], page, data["pages"]),
        )
        return
    if action == "reseller_custom_edit":
        item = await services.resellers.custom_price(callback_data.id)
        if not item:
            await safe_edit_or_answer(
                callback.message,
                "<b>❌ Reseller custom price not found.</b>",
                reply_markup=admin_reseller_custom_menu_keyboard(),
            )
            return
        await state.set_state(AdminStates.reseller_custom_price)
        await state.update_data(
            admin_reseller_custom_price_id=item["id"],
            admin_reseller_custom_user_id=item["reseller_user_id"],
            admin_reseller_custom_product_id=item["product_id"],
        )
        await safe_edit_or_answer(
            callback.message,
            f"<b>✏️ EDIT CUSTOM PRICE #{item['id']}</b>\n\n"
            f"Current price: <b>${money(item['custom_price'])}</b>\n\n"
            "Send the new price in USD. Expiry, note, and status will be preserved.",
            reply_markup=admin_back_keyboard("reseller_custom_prices", page=page),
        )
        return
    if action == "reseller_custom_toggle":
        updated = await services.resellers.toggle_custom_price(callback_data.id)
        await _log_admin_action(
            services,
            callback.from_user.id,
            "telegram_toggle_reseller_custom_price",
            "reseller_custom_price",
            callback_data.id,
            {"is_active": updated["is_active"]},
        )
        data = await services.resellers.custom_prices_page(page)
        await safe_edit_or_answer(
            callback.message,
            "<b>📋 RESELLER CUSTOM PRICES</b>\n\nStatus updated.",
            reply_markup=admin_reseller_custom_prices_keyboard(data["items"], page, data["pages"]),
        )
        return
    if action == "reseller_custom_delete":
        await safe_edit_or_answer(
            callback.message,
            "<b>⚠️ DELETE CUSTOM PRICE</b>\n\nAre you sure you want to delete this reseller custom price?",
            reply_markup=admin_reseller_custom_delete_confirm_keyboard(callback_data.id, page),
        )
        return
    if action == "reseller_custom_delete_confirm":
        deleted = await services.resellers.delete_custom_price(callback_data.id)
        await _log_admin_action(
            services,
            callback.from_user.id,
            "telegram_delete_reseller_custom_price",
            "reseller_custom_price",
            callback_data.id,
            {"user_id": deleted["reseller_user_id"], "product_id": deleted["product_id"]},
        )
        data = await services.resellers.custom_prices_page(page)
        await safe_edit_or_answer(
            callback.message,
            "<b>✅ CUSTOM PRICE DELETED</b>",
            reply_markup=admin_reseller_custom_prices_keyboard(data["items"], page, data["pages"]),
        )
        return
    if action == "maintenance":
        enabled = await services.app_settings.maintenance_enabled()
        await safe_edit_or_answer(callback.message, _maintenance_text(enabled), reply_markup=admin_maintenance_keyboard(enabled))
        return
    if action in {"maintenance_on", "maintenance_off"}:
        enabled = action == "maintenance_on"
        await services.app_settings.set_maintenance_enabled(enabled)
        await _log_admin_action(
            services,
            callback.from_user.id,
            "telegram_set_maintenance_mode",
            "setting",
            None,
            {"enabled": enabled},
        )
        await safe_edit_or_answer(callback.message, _maintenance_text(enabled), reply_markup=admin_maintenance_keyboard(enabled))
        return
    if action == "broadcast":
        await state.set_state(AdminStates.broadcast_content)
        await safe_edit_or_answer(
            callback.message,
            f"<b>📢 BROADCAST</b>\n{DIVIDER}\n\n"
            "Send the content you want to broadcast.\n\n"
            "<b>Supported:</b> text, photo, video, document, animation, captions, forwarded/copied Telegram messages.\n\n"
            "Send /cancel to stop before confirmation.",
            reply_markup=admin_back_keyboard("menu"),
        )
        return
    if action == "broadcast_cancel":
        await state.clear()
        await safe_edit_or_answer(
            callback.message,
            f"<b>❌ Broadcast Cancelled</b>\n{DIVIDER}\n\nNo broadcast was sent.",
            reply_markup=admin_back_keyboard("menu"),
        )
        return
    if action == "broadcast_confirm":
        data = await state.get_data()
        source_chat_id = data.get("broadcast_source_chat_id")
        source_message_id = data.get("broadcast_source_message_id")
        if not source_chat_id or not source_message_id:
            await safe_edit_or_answer(
                callback.message,
                f"<b>📢 BROADCAST</b>\n{DIVIDER}\n\nNo broadcast is waiting for confirmation.",
                reply_markup=admin_back_keyboard("menu"),
            )
            return
        try:
            broadcast_id = await services.broadcasts.create_copy(
                source_chat_id=int(source_chat_id),
                source_message_id=int(source_message_id),
                admin_id=callback.from_user.id,
            )
        except RuntimeError:
            await safe_edit_or_answer(
                callback.message,
                "<b>❌ Broadcast queue is unavailable.</b>\n\nRedis must be connected for background broadcasts.",
                reply_markup=admin_back_keyboard("menu"),
            )
            return
        await state.clear()
        await _log_admin_action(services, callback.from_user.id, "telegram_create_broadcast", "broadcast", broadcast_id)
        log = await services.broadcasts.get_log(broadcast_id)
        await safe_edit_or_answer(
            callback.message,
            _broadcast_progress_text(log),
            reply_markup=admin_broadcast_progress_keyboard(broadcast_id),
        )
        return
    if action == "broadcast_progress":
        log = await services.broadcasts.get_log(callback_data.id)
        await safe_edit_or_answer(
            callback.message,
            _broadcast_progress_text(log),
            reply_markup=admin_broadcast_progress_keyboard(callback_data.id) if log else admin_back_keyboard("menu"),
        )
        return
    if action == "settings":
        enabled = await services.resellers.enabled()
        maintenance = await services.app_settings.maintenance_enabled()
        text = (
            f"<b>⚙️ ADMIN SETTINGS</b>\n{DIVIDER}\n\n"
            f"🤝 <b>Reseller Dashboard:</b> {'Enabled' if enabled else 'Disabled'}\n"
            f"⚙️ <b>Maintenance Mode:</b> {'ON' if maintenance else 'OFF'}\n"
            f"🌐 <b>Web Admin:</b> {html.escape(services.settings.base_url)}/admin"
        )
        await safe_edit_or_answer(callback.message, text, reply_markup=admin_back_keyboard())
        return
    await safe_edit_or_answer(callback.message, "<b>🔒 Access denied.</b>", reply_markup=admin_back_keyboard())


@router.message(AdminStates.broadcast_content)
async def admin_broadcast_content(message: Message, state: FSMContext, services: ServiceContainer) -> None:
    if not _is_admin(message.from_user.id if message.from_user else None, services):
        await state.clear()
        await message.answer("🔒 Access denied.")
        return
    if (message.text or "").strip().casefold() == "/cancel":
        await state.clear()
        await message.answer(
            f"<b>❌ Broadcast Cancelled</b>\n{DIVIDER}\n\nNo broadcast was sent.",
            reply_markup=admin_back_keyboard("menu"),
        )
        return
    await state.update_data(
        broadcast_source_chat_id=message.chat.id,
        broadcast_source_message_id=message.message_id,
    )
    await message.answer(f"<b>📢 Broadcast Preview</b>\n{DIVIDER}")
    try:
        await message.bot.copy_message(
            chat_id=message.chat.id,
            from_chat_id=message.chat.id,
            message_id=message.message_id,
        )
    except TelegramAPIError:
        await state.clear()
        await message.answer(
            "<b>❌ This message cannot be copied for broadcast.</b>\n\nSend text, photo, video, document, animation, or a copyable Telegram message.",
            reply_markup=admin_back_keyboard("menu"),
        )
        return
    await message.answer(
        "<b>Send this broadcast to users?</b>",
        reply_markup=admin_broadcast_confirm_keyboard(),
    )


@router.message(AdminStates.stock_input)
async def admin_stock_input(message: Message, state: FSMContext, services: ServiceContainer) -> None:
    if not _is_admin(message.from_user.id if message.from_user else None, services):
        await message.answer("🔒 Access denied.")
        await state.clear()
        return
    if (message.text or "").strip().casefold() == "/cancel":
        await state.clear()
        await message.answer("ℹ️ Stock input cancelled.", reply_markup=admin_menu_keyboard())
        return
    data = await state.get_data()
    product_id = int(data["admin_stock_product_id"])
    result = await services.products.add_stock_report(product_id, (message.text or "").splitlines())
    product = await services.db.fetchrow("SELECT name, variant_name, duration_days FROM products WHERE id=$1", product_id)
    await state.clear()
    await _log_admin_action(
        services,
        message.from_user.id,
        "telegram_add_stock",
        "product",
        product_id,
        result,
    )
    variant = product["variant_name"] or duration_label(product["duration_days"])
    text = (
        f"<b>✅ Stock Added Successfully</b>\n{DIVIDER}\n\n"
        f"📦 <b>Product:</b> {html.escape(product['name'])}\n"
        f"🧩 <b>Variant:</b> {html.escape(str(variant))}\n"
        f"📥 <b>Added:</b> {result['added']}\n"
        f"⚠️ <b>Skipped duplicates:</b> {result['skipped']}\n"
        f"📊 <b>Available stock:</b> {result['available']}"
    )
    await message.answer(text, reply_markup=admin_back_keyboard("stock_product", id=product_id, page=1))


@router.message(AdminStates.order_search)
async def admin_order_search(message: Message, state: FSMContext, services: ServiceContainer) -> None:
    if not _is_admin(message.from_user.id if message.from_user else None, services):
        await state.clear()
        await message.answer("🔒 Access denied.")
        return
    raw = (message.text or "").strip()
    if not raw.isdigit():
        await message.answer("❌ Send a numeric order ID or Telegram user ID.")
        return
    value = int(raw)
    rows = await services.db.fetch(
        """
        SELECT o.id, o.status, o.total_amount, o.created_at, o.order_source,
               p.name AS product_name, u.telegram_id, u.username,
               u.first_name, u.last_name
        FROM orders o JOIN products p ON p.id=o.product_id JOIN users u ON u.id=o.user_id
        WHERE (o.id=$1 OR u.telegram_id=$1)
          AND o.deleted_at IS NULL
          AND o.status IN ('completed', 'paid', 'approved')
        ORDER BY o.created_at DESC LIMIT 8
        """,
        value,
    )
    await state.clear()
    items = [dict(row) for row in rows]
    await message.answer(
        "<b>🔎 ORDER SEARCH RESULTS</b>\n\n" + ("Select an order." if items else "No matching orders."),
        reply_markup=admin_orders_keyboard(items, 1, 1),
    )


@router.message(AdminStates.product_search)
async def admin_product_search(message: Message, state: FSMContext, services: ServiceContainer) -> None:
    if not _is_admin(message.from_user.id if message.from_user else None, services):
        await state.clear()
        await message.answer("🔒 Access denied.")
        return
    query = (message.text or "").strip()
    if len(query) < 2:
        await message.answer("❌ Send at least two characters.")
        return
    data = await _product_page(services, 1, query)
    await state.clear()
    await message.answer(
        f"<b>🔎 PRODUCT SEARCH</b>\n{DIVIDER}\n\nResults for: <b>{html.escape(query)}</b>",
        reply_markup=admin_products_keyboard(data["items"], 1, data["pages"]),
    )


@router.message(AdminStates.reseller_user)
async def admin_reseller_user_input(message: Message, state: FSMContext, services: ServiceContainer) -> None:
    if not _is_admin(message.from_user.id if message.from_user else None, services):
        await state.clear()
        await message.answer("🔒 Access denied.")
        return
    raw = (message.text or "").strip()
    if not raw.isdigit():
        await message.answer("❌ Send a valid Telegram ID or internal user ID.")
        return
    value = int(raw)
    user = await services.db.fetchrow(
        "SELECT id, telegram_id FROM users WHERE telegram_id=$1 OR id=$1 ORDER BY CASE WHEN telegram_id=$1 THEN 0 ELSE 1 END LIMIT 1",
        value,
    )
    if not user:
        await message.answer("❌ User not found.")
        return
    reseller = await services.resellers.grant_user(user["id"])
    await state.clear()
    await _log_admin_action(
        services,
        message.from_user.id,
        "telegram_grant_reseller",
        "reseller_user",
        reseller["id"],
        {"user_id": user["id"]},
    )
    await message.answer(f"✅ Reseller access enabled for <code>{user['telegram_id']}</code>.", reply_markup=admin_reseller_keyboard(await services.resellers.enabled()))


@router.message(AdminStates.reseller_price)
async def admin_reseller_price_input(message: Message, state: FSMContext, services: ServiceContainer) -> None:
    if not _is_admin(message.from_user.id if message.from_user else None, services):
        await state.clear()
        await message.answer("🔒 Access denied.")
        return
    try:
        price = Decimal((message.text or "").strip()).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        await message.answer("❌ Send a valid reseller price.")
        return
    if not price.is_finite() or price < 0:
        await message.answer("❌ Price cannot be negative.")
        return
    data = await state.get_data()
    product_id = int(data["admin_reseller_product_id"])
    saved = await services.resellers.save_price(product_id, price, True)
    await state.clear()
    await _log_admin_action(
        services,
        message.from_user.id,
        "telegram_save_reseller_price",
        "reseller_price",
        saved["id"],
        {"product_id": product_id},
    )
    await message.answer("✅ Reseller price saved successfully.", reply_markup=admin_reseller_keyboard(await services.resellers.enabled()))


@router.message(AdminStates.reseller_custom_user)
async def admin_reseller_custom_user_input(message: Message, state: FSMContext, services: ServiceContainer) -> None:
    if not _is_admin(message.from_user.id if message.from_user else None, services):
        await state.clear()
        await message.answer("🔒 Access denied.")
        return
    raw = (message.text or "").strip()
    if not raw.isdigit():
        await message.answer("❌ Send a valid reseller Telegram ID or internal user ID.")
        return
    lookup = int(raw)
    user = await services.db.fetchrow(
        """
        SELECT u.id, u.telegram_id
        FROM users u
        JOIN reseller_users ru ON ru.user_id = u.id
        WHERE u.telegram_id = $1 OR u.id = $1
        ORDER BY CASE WHEN u.telegram_id = $1 THEN 0 ELSE 1 END
        LIMIT 1
        """,
        lookup,
    )
    if not user:
        await message.answer("❌ Reseller user not found. Add the user as a reseller first.")
        return
    await state.update_data(
        admin_reseller_custom_user_id=user["id"],
        admin_reseller_custom_telegram_id=user["telegram_id"],
    )
    data = await _product_page(services, 1)
    await message.answer(
        f"<b>💎 SELECT PRODUCT / VARIANT</b>\n{DIVIDER}\n\n"
        f"Reseller: <code>{user['telegram_id']}</code>",
        reply_markup=admin_reseller_custom_products_keyboard(data["items"], 1, data["pages"]),
    )


@router.message(AdminStates.reseller_custom_price)
async def admin_reseller_custom_price_input(message: Message, state: FSMContext, services: ServiceContainer) -> None:
    if not _is_admin(message.from_user.id if message.from_user else None, services):
        await state.clear()
        await message.answer("🔒 Access denied.")
        return
    try:
        price = Decimal((message.text or "").strip()).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        await message.answer("❌ Send a valid custom reseller price.")
        return
    if not price.is_finite() or price < 0:
        await message.answer("❌ Price cannot be negative.")
        return
    data = await state.get_data()
    custom_price_id = data.get("admin_reseller_custom_price_id")
    if custom_price_id:
        existing = await services.resellers.custom_price(int(custom_price_id))
        if not existing:
            await state.clear()
            await message.answer("❌ Reseller custom price not found.", reply_markup=admin_reseller_custom_menu_keyboard())
            return
        saved = await services.resellers.update_custom_price(
            int(custom_price_id),
            price=price,
            expires_at=existing.get("expires_at"),
            admin_note=existing.get("admin_note"),
            is_active=bool(existing.get("is_active")),
        )
        action = "telegram_edit_reseller_custom_price"
    else:
        user_id = int(data["admin_reseller_custom_user_id"])
        product_id = int(data["admin_reseller_custom_product_id"])
        saved = await services.resellers.save_custom_price(
            user_id=user_id,
            product_id=product_id,
            price=price,
            is_active=True,
        )
        action = "telegram_save_reseller_custom_price"
    await state.clear()
    await _log_admin_action(
        services,
        message.from_user.id,
        action,
        "reseller_custom_price",
        saved["id"],
        {"user_id": saved["reseller_user_id"], "product_id": saved["product_id"]},
    )
    page = await services.resellers.custom_prices_page(1)
    await message.answer(
        "✅ Reseller custom price saved successfully.",
        reply_markup=admin_reseller_custom_prices_keyboard(page["items"], 1, page["pages"]),
    )
