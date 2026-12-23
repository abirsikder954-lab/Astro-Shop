from __future__ import annotations

import html
import re
from typing import Any

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from app.bot.callbacks import MenuCallback, TicketCallback
from app.bot.keyboards import (
    support_keyboard,
    support_transactions_keyboard,
    ticket_cancel_keyboard,
    ticket_view_keyboard,
    tickets_keyboard,
)
from app.bot.states import TicketStates
from app.bot.telegram import safe_edit_or_answer
from app.services.container import ServiceContainer

router = Router(name="tickets")
DIVIDER = "━━━━━━━━━━━━━━━━━━"


async def _edit_or_answer(message: Message, text: str, *, reply_markup=None) -> None:
    await safe_edit_or_answer(message, text, reply_markup=reply_markup)


async def _send_support_center(message: Message, *, edit: bool = False) -> None:
    text = (
        "<b>🎫 ASTRO SHOP SUPPORT CENTER</b>\n"
        f"{DIVIDER}\n\n"
        "Open a support ticket for a completed order or approved deposit.\n\n"
        "Choose an issue type below."
    )
    if edit:
        await _edit_or_answer(message, text, reply_markup=support_keyboard())
    else:
        await message.answer(text, reply_markup=support_keyboard())


def _extract_reference_id(raw: str) -> int | None:
    parts = re.findall(r"\d+", raw or "")
    if not parts:
        return None
    try:
        return int(parts[-1])
    except ValueError:
        return None


def _ticket_code(ticket_id: int) -> str:
    return f"TKT-{ticket_id:05d}"


def _deposit_code(topup_id: int) -> str:
    return f"DEP-{topup_id:04d}"


def _order_code(order_id: int) -> str:
    return f"ORD-{order_id:04d}"


def _deposit_label(row: dict[str, Any] | None, fallback_id: int | None = None) -> str:
    if row and row.get("reference_code"):
        return str(row["reference_code"])
    topup_id = int(row["id"] if row else fallback_id or 0)
    return _deposit_code(topup_id)


def _created_at_label(value: object) -> str:
    if isinstance(value, str):
        return value[:16] if value else "Unknown"
    if value:
        return value.strftime("%Y-%m-%d %H:%M")
    return "Unknown"


def _reference_prompt() -> str:
    return (
        "<b>🎫 OPEN SUPPORT TICKET</b>\n"
        f"{DIVIDER}\n\n"
        "<b>📝 Enter your Transaction ID</b>\n\n"
        "<b>Accepted IDs:</b>\n\n"
        "📦 <b>Order ID</b>\n"
        "Example:\n"
        "<code>ORD_1234567890_123</code>\n\n"
        "💳 <b>Deposit ID</b>\n"
        "Example:\n"
        "<code>DEP_1234567890_123</code>\n\n"
        f"{DIVIDER}\n\n"
        "✅ Only completed orders or approved deposits can open tickets."
    )


def _transaction_not_found_text() -> str:
    return (
        "<b>❌ Transaction Not Found</b>\n\n"
        "Only completed orders or approved deposits can be used for support tickets."
    )


async def _user_deposits(services: ServiceContainer, user_id: int) -> list[dict[str, Any]]:
    rows = await services.db.fetch(
        """
        SELECT id, reference_code, amount, method, status, created_at
        FROM topups
        WHERE user_id = $1
          AND purpose = 'balance'
          AND status IN ('approved', 'completed')
        ORDER BY created_at DESC
        LIMIT 10
        """,
        user_id,
    )
    return [dict(row) for row in rows]


async def _user_orders(services: ServiceContainer, user_id: int) -> list[dict[str, Any]]:
    rows = await services.db.fetch(
        """
        SELECT o.id, o.total_amount, o.status, o.created_at, p.name AS product_name
        FROM orders o
        JOIN products p ON p.id = o.product_id
        WHERE o.user_id = $1
          AND o.status = 'completed'
        ORDER BY o.created_at DESC
        LIMIT 10
        """,
        user_id,
    )
    return [dict(row) for row in rows]


async def _find_user_deposit(services: ServiceContainer, user_id: int, reference_id: int) -> dict[str, Any] | None:
    row = await services.db.fetchrow(
        """
        SELECT id, reference_code, amount, method, status, created_at
        FROM topups
        WHERE id = $1
          AND user_id = $2
          AND purpose = 'balance'
          AND status IN ('approved', 'completed')
        """,
        reference_id,
        user_id,
    )
    return dict(row) if row else None


async def _find_user_deposit_reference(services: ServiceContainer, user_id: int, raw: str) -> dict[str, Any] | None:
    clean = (raw or "").strip()
    if clean:
        row = await services.db.fetchrow(
            """
            SELECT id, reference_code, amount, method, status, created_at
            FROM topups
            WHERE user_id = $1
              AND purpose = 'balance'
              AND status IN ('approved', 'completed')
              AND upper(reference_code) = upper($2)
            """,
            user_id,
            clean,
        )
        if row:
            return dict(row)
    reference_id = _extract_reference_id(clean)
    if reference_id is None:
        return None
    return await _find_user_deposit(services, user_id, reference_id)


async def _find_user_order(services: ServiceContainer, user_id: int, reference_id: int) -> dict[str, Any] | None:
    row = await services.db.fetchrow(
        """
        SELECT o.id, o.total_amount, o.status, o.created_at, p.name AS product_name
        FROM orders o
        JOIN products p ON p.id = o.product_id
        WHERE o.id = $1
          AND o.user_id = $2
          AND o.status = 'completed'
        """,
        reference_id,
        user_id,
    )
    return dict(row) if row else None


async def _find_user_order_reference(services: ServiceContainer, user_id: int, raw: str) -> dict[str, Any] | None:
    reference_id = _extract_reference_id(raw)
    if reference_id is None:
        return None
    return await _find_user_order(services, user_id, reference_id)


async def _show_transaction_list(callback: CallbackQuery, kind: str, db_user: dict, services: ServiceContainer) -> None:
    rows = await _user_deposits(services, db_user["id"]) if kind == "deposit" else await _user_orders(services, db_user["id"])
    title = "💳 SELECT DEPOSIT" if kind == "deposit" else "📦 SELECT ORDER"
    if not rows:
        text = (
            f"<b>{title}</b>\n"
            f"{DIVIDER}\n\n"
            "No completed transactions found for your account.\n\n"
            "You may enter a valid ID manually."
        )
    else:
        text = (
            f"<b>{title}</b>\n"
            f"{DIVIDER}\n\n"
            "Choose a completed transaction below, or enter the ID manually."
        )
    await _edit_or_answer(callback.message, text, reply_markup=support_transactions_keyboard(kind, rows))


async def _ask_issue_message(message: Message, state: FSMContext, *, kind: str, reference_id: int, label: str) -> None:
    await state.set_state(TicketStates.message)
    await state.update_data(issue_type=kind, reference_id=reference_id, reference_label=label)
    await _edit_or_answer(
        message,
        "<b>📝 Describe your issue</b>\n"
        f"{DIVIDER}\n\n"
        f"🧾 <b>Transaction:</b> <code>{html.escape(label)}</code>\n\n"
        "Send a short message for the support team.",
        reply_markup=ticket_cancel_keyboard(),
    )


async def _notify_admins(message: Message, services: ServiceContainer, db_user: dict, ticket: dict, body: str) -> None:
    linked = ticket["subject"]
    admin_text = (
        "<b>🎫 New Verified Support Ticket</b>\n\n"
        f"🎫 <b>Ticket ID:</b> <code>{_ticket_code(ticket['id'])}</code>\n"
        f"👤 <b>User:</b> <code>{db_user['telegram_id']}</code> @{html.escape(db_user.get('username') or '-')}\n"
        f"🧾 <b>Linked Transaction:</b> <code>{html.escape(linked)}</code>\n"
        f"📂 <b>Type:</b> <b>{html.escape(ticket['category'])}</b>\n\n"
        f"📝 <b>Message:</b>\n{html.escape(body)}"
    )
    for admin_id in services.settings.admin_ids:
        try:
            await message.bot.send_message(admin_id, admin_text)
        except Exception:
            continue


@router.message(F.text.in_({"🎫 Support", "🎫 Support Center", "🎧 Support Center", "📞 Support", "🎧 Support"}))
async def support_center(message: Message) -> None:
    await _send_support_center(message)


@router.callback_query(MenuCallback.filter(F.action == "support"))
async def support_center_callback(callback: CallbackQuery) -> None:
    await callback.answer()
    await _send_support_center(callback.message, edit=True)


@router.callback_query(TicketCallback.filter())
async def ticket_callback(
    callback: CallbackQuery,
    callback_data: TicketCallback,
    state: FSMContext,
    db_user: dict,
    services: ServiceContainer,
) -> None:
    await callback.answer()
    action = callback_data.action

    if action == "cancel":
        await state.clear()
        await _send_support_center(callback.message, edit=True)
        return
    if action == "open":
        await state.clear()
        await _send_support_center(callback.message, edit=True)
        return
    if action == "deposit_issue":
        await state.clear()
        await _show_transaction_list(callback, "deposit", db_user, services)
        return
    if action == "order_issue":
        await state.clear()
        await _show_transaction_list(callback, "order", db_user, services)
        return
    if action == "deposit_manual":
        await state.set_state(TicketStates.subject)
        await state.update_data(issue_type="deposit")
        await _edit_or_answer(callback.message, _reference_prompt(), reply_markup=ticket_cancel_keyboard())
        return
    if action == "order_manual":
        await state.set_state(TicketStates.subject)
        await state.update_data(issue_type="order")
        await _edit_or_answer(callback.message, _reference_prompt(), reply_markup=ticket_cancel_keyboard())
        return
    if action == "deposit_select":
        deposit = await _find_user_deposit(services, db_user["id"], callback_data.id)
        if not deposit:
            await callback.answer("❌ Transaction Not Found", show_alert=True)
            return
        await _ask_issue_message(callback.message, state, kind="deposit", reference_id=deposit["id"], label=_deposit_label(deposit))
        return
    if action == "order_select":
        order = await _find_user_order(services, db_user["id"], callback_data.id)
        if not order:
            await callback.answer("❌ Transaction Not Found", show_alert=True)
            return
        await _ask_issue_message(callback.message, state, kind="order", reference_id=order["id"], label=_order_code(order["id"]))
        return
    if action == "list":
        tickets = await services.tickets.user_tickets(db_user["id"])
        if not tickets:
            await _edit_or_answer(callback.message, "🎫 You have no support tickets yet.", reply_markup=support_keyboard())
        else:
            await _edit_or_answer(
                callback.message,
                "<b>🎫 Your Support Tickets</b>\n\nSelect a ticket to view the conversation.",
                reply_markup=tickets_keyboard(tickets),
            )
        return
    if action == "view":
        ticket = await services.tickets.get(callback_data.id)
        if not ticket or ticket["user_id"] != db_user["id"]:
            await callback.answer("Ticket not found.", show_alert=True)
            return
        messages = await services.tickets.messages(ticket["id"])
        lines = []
        for item in messages[-12:]:
            sender = "👤 You" if item["sender_type"] == "user" else "🎫 Support"
            lines.append(f"<b>{sender}</b>\n{html.escape(item['message'])}")
        linked = ticket["subject"]
        await _edit_or_answer(
            callback.message,
            f"<b>🎫 Ticket {_ticket_code(ticket['id'])}</b>\n\n"
            f"🧾 <b>Transaction:</b> <code>{html.escape(linked)}</code>\n"
            f"📂 <b>Category:</b> <b>{html.escape(ticket['category'])}</b>\n"
            f"📊 <b>Status:</b> <b>{ticket['status']}</b>\n\n"
            + "\n\n".join(lines),
            reply_markup=ticket_view_keyboard(ticket["id"], ticket["status"] == "closed"),
        )
        return
    if action == "reply":
        ticket = await services.tickets.get(callback_data.id)
        if not ticket or ticket["user_id"] != db_user["id"]:
            await callback.answer("Ticket not found.", show_alert=True)
            return
        if ticket["status"] == "closed":
            await callback.answer("Ticket is already closed.", show_alert=True)
            return
        await state.set_state(TicketStates.reply)
        await state.update_data(ticket_id=ticket["id"])
        await _edit_or_answer(
            callback.message,
            "<b>✍️ Reply to Support</b>\n\n"
            f"🎫 <b>Ticket ID:</b> <code>{_ticket_code(ticket['id'])}</code>\n"
            "<b>Send your reply message.</b>",
            reply_markup=ticket_cancel_keyboard(),
        )


@router.message(TicketStates.subject)
async def ticket_manual_reference(message: Message, state: FSMContext, db_user: dict, services: ServiceContainer) -> None:
    data = await state.get_data()
    raw = (message.text or "").strip()
    lowered = raw.casefold()
    kind = data.get("issue_type")
    if lowered.startswith("dep"):
        kind = "deposit"
    elif lowered.startswith("ord"):
        kind = "order"

    if kind == "deposit":
        found = await _find_user_deposit_reference(services, db_user["id"], raw)
        if not found:
            await message.answer(_transaction_not_found_text(), reply_markup=ticket_cancel_keyboard())
            return
        await _ask_issue_message(message, state, kind="deposit", reference_id=found["id"], label=_deposit_label(found))
        return

    if kind == "order":
        found = await _find_user_order_reference(services, db_user["id"], raw)
        if not found:
            await message.answer(_transaction_not_found_text(), reply_markup=ticket_cancel_keyboard())
            return
        await _ask_issue_message(message, state, kind="order", reference_id=found["id"], label=_order_code(found["id"]))
        return

    await message.answer(_transaction_not_found_text(), reply_markup=ticket_cancel_keyboard())


@router.message(TicketStates.message)
async def ticket_issue_message(message: Message, state: FSMContext, db_user: dict, services: ServiceContainer) -> None:
    body = (message.text or "").strip()
    if len(body) < 3:
        await message.answer("📝 Please describe your issue in a little more detail.")
        return
    data = await state.get_data()
    await state.clear()
    kind = str(data.get("issue_type"))
    reference_id = int(data["reference_id"])
    label = str(data.get("reference_label") or "")

    if kind == "deposit":
        found = await _find_user_deposit(services, db_user["id"], reference_id)
        category = "Deposit Issue"
        subject = _deposit_label(found, reference_id) if found else label
        order_id = None
        topup_id = reference_id
    else:
        found = await _find_user_order(services, db_user["id"], reference_id)
        category = "Order Issue"
        subject = _order_code(reference_id)
        order_id = reference_id
        topup_id = None
    if not found:
        await message.answer(_transaction_not_found_text(), reply_markup=support_keyboard())
        return

    ticket = await services.tickets.create(
        user_id=db_user["id"],
        subject=subject,
        category=category,
        message=body,
        order_id=order_id,
        topup_id=topup_id,
    )
    await message.answer(
        "<b>🎫 Ticket Created</b>\n\n"
        f"📦 <b>Transaction:</b> <code>{html.escape(subject)}</code>\n"
        f"🆔 <b>Ticket ID:</b> <code>{_ticket_code(ticket['id'])}</code>\n"
        f"📅 <b>Created:</b> <b>{_created_at_label(ticket.get('created_at'))}</b>\n\n"
        "Our support team will review your request.",
        reply_markup=support_keyboard(),
    )
    await _notify_admins(message, services, db_user, ticket, body)


@router.message(TicketStates.category)
async def ticket_category_legacy(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer("Please open support again and select Deposit Issue or Order Issue.", reply_markup=support_keyboard())


@router.message(TicketStates.reply)
async def ticket_reply(message: Message, state: FSMContext, db_user: dict, services: ServiceContainer) -> None:
    body = (message.text or "").strip()
    if len(body) < 2:
        await message.answer("📝 Please send a valid reply.")
        return
    data = await state.get_data()
    await state.clear()
    try:
        ticket = await services.tickets.user_reply(int(data["ticket_id"]), db_user["id"], body)
    except ValueError as exc:
        await message.answer(f"❌ Reply failed\n📌 Reason: {exc}")
        return
    await message.answer(
        "<b>✅ Reply Sent</b>\n\n"
        f"🎫 <b>Ticket ID:</b> <code>{_ticket_code(ticket['id'])}</code>",
        reply_markup=support_keyboard(),
    )
    admin_text = (
        "<b>🎫 Ticket Reply</b>\n\n"
        f"🎫 <b>Ticket ID:</b> <code>{_ticket_code(ticket['id'])}</code>\n"
        f"👤 <b>User:</b> <code>{db_user['telegram_id']}</code>\n"
        f"📝 <b>Message:</b>\n{html.escape(body)}"
    )
    for admin_id in services.settings.admin_ids:
        try:
            await message.bot.send_message(admin_id, admin_text)
        except Exception:
            continue
