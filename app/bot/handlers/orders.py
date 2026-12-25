from __future__ import annotations

import csv
import html
import io
import asyncio
import logging

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import BufferedInputFile, CallbackQuery, Message

from app.bot.callbacks import MenuCallback, OrderCallback
from app.bot.keyboards import back_to_orders_keyboard, back_to_shop_keyboard, order_detail_keyboard, orders_keyboard
from app.bot.messages import duration_label, license_key_lines
from app.bot.states import ReviewStates
from app.bot.telegram import safe_edit_or_answer
from app.core.perf import run_background
from app.services.container import ServiceContainer

router = Router(name="orders")
DIVIDER = "━━━━━━━━━━━━━━━━━━━━"
logger = logging.getLogger(__name__)


async def _edit_or_answer(message: Message, text: str, *, reply_markup=None) -> None:
    await safe_edit_or_answer(message, text, reply_markup=reply_markup)


def _datetime_label(value: object) -> str:
    if isinstance(value, str):
        return value[:16] if value else "Unknown"
    if value:
        return value.strftime("%Y-%m-%d %H:%M")
    return "Unknown"


def _order_card(order: dict, currency: str, include_keys: bool = False) -> str:
    text = (
        f"<b>🧾 Order #{order['id']}</b>\n\n"
        f"📦 <b>Product:</b> <b>{html.escape(order['product_name'])}</b>\n"
        f"🔢 <b>Quantity:</b> <b>{order.get('quantity', 1)}</b>\n"
        f"💰 <b>Amount:</b> <b>{order['total_amount']} {currency}</b>\n"
        f"🏦 <b>Payment:</b> <b>{html.escape(order.get('payment_method') or order.get('payment_source') or '-')}</b>\n"
        f"📌 <b>Status:</b> <b>{order['status']}</b>\n"
        f"📅 <b>Date:</b> <b>{_datetime_label(order.get('created_at'))}</b>"
    )
    if order.get("rejected_reason"):
        text += f"\n📌 <b>Reason:</b> <b>{html.escape(order['rejected_reason'])}</b>"
    if include_keys and order["status"] == "completed":
        text += f"\n\n🔑 <b>Delivered Keys:</b>\n{license_key_lines(order.get('delivered_payload'))}"
    return text


def _csv_bytes(orders: list[dict]) -> bytes:
    stream = io.StringIO()
    writer = csv.writer(stream)
    writer.writerow(["Order ID", "Product", "Quantity", "Amount", "Payment Method", "Status", "Date", "Delivered Keys"])
    for order in orders:
        writer.writerow(
            [
                order["id"],
                order["product_name"],
                order.get("quantity", 1),
                order["total_amount"],
                order.get("payment_method") or order.get("payment_source") or "-",
                order["status"],
                order["created_at"],
                (order.get("delivered_payload") or "").replace("\n", " "),
            ]
        )
    return stream.getvalue().encode("utf-8-sig")


def _pdf_bytes(lines: list[str]) -> bytes:
    escaped_lines = [line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") for line in lines]
    text = "BT /F1 11 Tf 50 790 Td 14 TL " + " T* ".join(f"({line}) Tj" for line in escaped_lines) + " ET"
    stream = text.encode("latin-1", errors="replace")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 842] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
    ]
    output = io.BytesIO()
    output.write(b"%PDF-1.4\n")
    offsets = [0]
    for index, obj in enumerate(objects, start=1):
        offsets.append(output.tell())
        output.write(f"{index} 0 obj\n".encode())
        output.write(obj)
        output.write(b"\nendobj\n")
    xref = output.tell()
    output.write(f"xref\n0 {len(objects) + 1}\n".encode())
    output.write(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        output.write(f"{offset:010d} 00000 n \n".encode())
    output.write(f"trailer << /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode())
    return output.getvalue()


def _order_summary_line(order: dict, currency: str) -> str:
    return (
        f"🧾 <b>#{order['id']}</b> | "
        f"{html.escape(order['product_name'])} | "
        f"{order['total_amount']} {currency} | "
        f"<b>{order['status']}</b>"
    )


async def _send_order_export(message: Message, services: ServiceContainer, user_id: int, action: str) -> None:
    orders = await services.orders.history(user_id, limit=200)
    if action == "export_csv":
        await message.answer_document(
            BufferedInputFile(_csv_bytes(orders), filename="astro-shop-completed-orders.csv"),
            caption="📤 Your ASTRO SHOP completed-order CSV is ready.",
        )
        return
    lines = ["ASTRO SHOP Completed Orders", ""]
    for order in orders[:45]:
        lines.append(
            f"#{order['id']} | {order['product_name']} | Qty {order.get('quantity', 1)} | "
            f"{order['total_amount']} {services.settings.currency} | {order['status']}"
        )
    await message.answer_document(
        BufferedInputFile(_pdf_bytes(lines), filename="astro-shop-completed-orders.pdf"),
        caption="📤 Your ASTRO SHOP completed-order PDF is ready.",
    )


async def _send_order_history(message: Message, db_user: dict, services: ServiceContainer, *, edit: bool = False) -> None:
    orders = await services.orders.history(db_user["id"], limit=20)
    if not orders:
        text = (
            "<b>📦 ASTRO SHOP ORDERS</b>\n"
            f"{DIVIDER}\n\n"
            "<b>📦 No completed orders found.</b>\n\n"
            "Your completed purchases will appear here after successful payment."
        )
        if edit:
            await _edit_or_answer(message, text, reply_markup=back_to_shop_keyboard())
        else:
            await message.answer(text, reply_markup=back_to_shop_keyboard())
        return
    lines = "\n".join(_order_summary_line(order, services.settings.currency) for order in orders[:8])
    text = (
        "<b>📦 COMPLETED ORDERS</b>\n"
        f"{DIVIDER}\n\n"
        "<b>Here are your completed purchases.</b>\n\n"
        f"{lines}\n\n"
        "📤 <b>Export or open an order below.</b>"
    )
    if edit:
        await _edit_or_answer(message, text, reply_markup=orders_keyboard(orders))
    else:
        await message.answer(text, reply_markup=orders_keyboard(orders))


@router.message(F.text.in_({"📦 My Orders", "📦 Orders", "🛒 Orders"}))
async def order_history(message: Message, db_user: dict, services: ServiceContainer) -> None:
    await _send_order_history(message, db_user, services)


@router.callback_query(MenuCallback.filter(F.action == "orders"))
async def order_history_callback(callback: CallbackQuery, db_user: dict, services: ServiceContainer) -> None:
    await callback.answer()
    await _send_order_history(callback.message, db_user, services, edit=True)


@router.callback_query(OrderCallback.filter())
async def order_callback(
    callback: CallbackQuery,
    callback_data: OrderCallback,
    state: FSMContext,
    db_user: dict,
    services: ServiceContainer,
) -> None:
    if callback_data.action == "list":
        await callback.answer()
        await _send_order_history(callback.message, db_user, services, edit=True)
        return
    if callback_data.action in {"export_csv", "export_pdf"}:
        await callback.answer("Preparing file...")
        asyncio.create_task(
            run_background(
                _send_order_export(callback.message, services, db_user["id"], callback_data.action),
                logger,
                "order_export",
            )
        )
        return

    order = await services.db.fetchrow(
        """
        SELECT o.*, p.name AS product_name, p.duration_days
        FROM orders o
        JOIN products p ON p.id = o.product_id
        WHERE o.id = $1 AND o.user_id = $2
          AND o.deleted_at IS NULL
          AND o.status IN ('completed', 'paid', 'approved')
        """,
        callback_data.id,
        db_user["id"],
    )
    if not order:
        await callback.answer("This order is not available in completed orders.", show_alert=True)
        return
    order = dict(order)
    if callback_data.action == "detail":
        await callback.answer()
        detail = _order_card(order, services.settings.currency, include_keys=True)
        detail += f"\n\n⏱ <b>Duration:</b> <b>{duration_label(order.get('duration_days'))}</b>"
        await _edit_or_answer(
            callback.message,
            detail,
            reply_markup=(
                order_detail_keyboard(order["id"])
                if order["status"] == "completed" and order.get("delivered_payload")
                else back_to_orders_keyboard()
            ),
        )
        return
    if callback_data.action == "refund":
        await callback.answer("Refund requests are not available from completed orders.", show_alert=True)
        return
    if callback_data.action == "review":
        await callback.answer()
        await state.set_state(ReviewStates.rating)
        await state.update_data(order_id=order["id"])
        await _edit_or_answer(callback.message, "⭐ <b>Send a rating from 1 to 5.</b>", reply_markup=back_to_shop_keyboard())


@router.message(ReviewStates.rating)
async def review_rating(message: Message, state: FSMContext) -> None:
    try:
        rating = int((message.text or "").strip())
    except ValueError:
        await message.answer("⭐ Send a number from 1 to 5.")
        return
    if rating < 1 or rating > 5:
        await message.answer("⭐ Rating must be from 1 to 5.")
        return
    await state.update_data(rating=rating)
    await state.set_state(ReviewStates.comment)
    await message.answer("📝 Send a short review comment, or send <code>skip</code>.")


@router.message(ReviewStates.comment)
async def review_comment(message: Message, state: FSMContext, db_user: dict, services: ServiceContainer) -> None:
    data = await state.get_data()
    await state.clear()
    comment = (message.text or "").strip()
    if comment.lower() == "skip":
        comment = ""
    try:
        await services.orders.create_review(db_user["id"], int(data["order_id"]), int(data["rating"]), comment)
    except ValueError as exc:
        await message.answer(f"❌ Review failed\n📌 Reason: {exc}")
        return
    await message.answer("✅ Thanks. Your review was saved.", reply_markup=back_to_shop_keyboard())
