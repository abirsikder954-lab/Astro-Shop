from __future__ import annotations

import asyncio
import html
import logging
import time
from decimal import Decimal, InvalidOperation
from typing import Any

from aiogram import F, Router
from aiogram.types import CallbackQuery, Message

from app.bot.callbacks import MenuCallback, TransactionHistoryCallback
from app.bot.keyboards import (
    back_to_shop_keyboard,
    profile_keyboard,
    referral_keyboard,
    transaction_history_empty_keyboard,
    transaction_history_keyboard,
)
from app.bot.messages import money
from app.bot.telegram import safe_edit_or_answer
from app.services.container import ServiceContainer

router = Router(name="account")
DIVIDER = "━━━━━━━━━━━━━━━━━━━━"
logger = logging.getLogger(__name__)


async def _edit_or_answer(message: Message, text: str, *, reply_markup=None) -> None:
    await safe_edit_or_answer(message, text, reply_markup=reply_markup)


def _display_username(db_user: dict) -> str:
    username = db_user.get("username")
    return f"@{html.escape(username)}" if username else "Not set"


def _joined_date(created_at: object) -> str:
    if isinstance(created_at, str):
        return created_at[:10] if created_at else "Unknown"
    if created_at:
        return created_at.strftime("%Y-%m-%d")
    return "Unknown"


async def _profile_data(db_user: dict, services: ServiceContainer) -> dict:
    cache_key = services.cache.key("profile", db_user["id"])
    cached = await services.cache.get_json(cache_key)
    if cached is not None:
        logger.info("PROFILE_CACHE_HIT user_id=%s", db_user["id"])
        return cached

    logger.info("PROFILE_CACHE_MISS user_id=%s", db_user["id"])
    summary, referral_stats = await asyncio.gather(
        services.users.account_summary(db_user["id"]),
        services.referrals.stats(db_user["id"]),
    )
    referral_summary = referral_stats["summary"]
    data = {
        "telegram_id": db_user.get("telegram_id"),
        "username": db_user.get("username"),
        "balance": str(db_user.get("balance") or "0"),
        "total_orders": int(summary.get("total_orders") or 0),
        "referral_earnings": str(referral_summary.get("earned_bonus") or "0"),
        "joined": _joined_date(db_user.get("created_at")),
    }
    await services.cache.set_json(cache_key, data, ttl=10)
    return data


async def _profile_text(db_user: dict, services: ServiceContainer) -> str:
    start = time.perf_counter()
    data = await _profile_data(db_user, services)
    elapsed_ms = (time.perf_counter() - start) * 1000
    logger.info("PROFILE_RENDER_TIME user_id=%s ms=%.1f", db_user["id"], elapsed_ms)
    return (
        "<b>👤 ASTRO SHOP PROFILE</b>\n"
        f"{DIVIDER}\n\n"
        f"🆔 <b>User ID:</b> <code>{data['telegram_id']}</code>\n"
        f"👤 <b>Username:</b> <b>{_display_username(db_user)}</b>\n"
        f"💰 <b>Balance:</b> <b>${money(data['balance'])}</b>\n"
        f"📦 <b>Orders:</b> <b>{data['total_orders']}</b>\n"
        f"🎁 <b>Referral Earnings:</b> <b>${money(data['referral_earnings'])}</b>\n"
        f"📅 <b>Joined:</b> <b>{html.escape(data['joined'])}</b>"
    )


async def _send_profile(message: Message, db_user: dict, services: ServiceContainer, *, edit: bool = False) -> None:
    try:
        text = await _profile_text(db_user, services)
    except Exception:
        logger.exception("PROFILE_RENDER_FAILED user_id=%s", db_user.get("id"))
        text = "❌ <b>Profile temporarily unavailable.</b>\nPlease try again later."
    if edit:
        await _edit_or_answer(message, text, reply_markup=profile_keyboard())
    else:
        await message.answer(text, reply_markup=profile_keyboard())


@router.message(F.text.in_({"👤 Profile", "👤 My Account"}))
async def account(message: Message, db_user: dict, services: ServiceContainer) -> None:
    await _send_profile(message, db_user, services)


@router.callback_query(MenuCallback.filter(F.action == "profile"))
async def account_callback(callback: CallbackQuery, db_user: dict, services: ServiceContainer) -> None:
    await callback.answer()
    await _send_profile(callback.message, db_user, services, edit=True)


def _status_label(status: Any) -> str:
    normalized = str(status or "").strip().casefold()
    if normalized in {"approved", "completed", "rewarded", "refunded"}:
        return "✅ Completed"
    if normalized in {"pending", "waiting_review", "awaiting_payment", "pending_payment", "unpaid"}:
        return "⏳ Pending"
    if normalized in {"rejected", "cancelled", "failed", "abandoned"}:
        return "❌ Failed / Cancelled"
    return html.escape(str(status or "Unknown").title())


def _mask_txid(value: Any) -> str:
    txid = str(value or "").strip()
    if not txid:
        return "N/A"
    tail = txid[-4:] if len(txid) >= 4 else txid
    return f"****{html.escape(tail)}"


def _date_label(value: object) -> str:
    if isinstance(value, str):
        return value[:16] if value else "Unknown"
    if value:
        return value.strftime("%Y-%m-%d %H:%M")
    return "Unknown"


def _amount_text(value: Any, fallback: Any = None, *, signed: bool = False) -> str:
    if value is None:
        return html.escape(str(fallback or "N/A"))
    try:
        amount = Decimal(str(value)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return html.escape(str(fallback or value or "N/A"))
    if amount < 0:
        return f"-${money(abs(amount))}"
    prefix = "+" if signed and amount > 0 else ""
    return f"{prefix}${money(amount)}"


def _transaction_type_label(row: dict[str, Any]) -> str:
    source = str(row.get("source") or "")
    raw_type = str(row.get("type_label") or "")
    if source == "topup":
        return "Add Balance" if row.get("purpose") != "order" else "Direct Payment"
    if source == "order":
        return "Product Purchase"
    if source == "spin":
        return "Lucky Spin"
    if source == "coupon":
        return "Coupon Discount"
    type_map = {
        "refund": "Refund",
        "referral_bonus": "Referral Earnings",
        "admin_adjustment": "Admin Balance Adjustment",
        "coupon": "Coupon Reward",
    }
    return type_map.get(raw_type, raw_type.replace("_", " ").title() or "Transaction")


def _transaction_card(row: dict[str, Any]) -> str:
    source = str(row.get("source") or "")
    type_label = html.escape(_transaction_type_label(row))
    status = _status_label(row.get("status"))
    created = _date_label(row.get("created_at"))
    lines = [
        f"<b>Type:</b> {type_label}",
        f"<b>Status:</b> {status}",
    ]
    if source == "order":
        lines.append(f"<b>Product:</b> {html.escape(str(row.get('product_name') or 'Product'))}")
        lines.append(f"<b>Amount:</b> {_amount_text(row.get('amount_value'))}")
        if row.get("method"):
            lines.append(f"<b>Payment:</b> {html.escape(str(row['method']))}")
    elif source == "topup":
        lines.append(f"<b>Amount:</b> {_amount_text(row.get('amount_value'))}")
        lines.append(f"<b>Method:</b> {html.escape(str(row.get('method') or 'Manual Payment'))}")
        lines.append(f"<b>TXID:</b> <code>{_mask_txid(row.get('transaction_id'))}</code>")
    elif source == "spin":
        lines.append(f"<b>Reward:</b> {html.escape(str(row.get('product_name') or 'Reward'))}")
        lines.append(f"<b>Value:</b> {html.escape(str(row.get('value_text') or 'N/A'))}")
    elif source == "coupon":
        lines.append(f"<b>Amount:</b> {_amount_text(row.get('amount_value'))}")
        if row.get("product_name"):
            lines.append(f"<b>Details:</b> {html.escape(str(row['product_name']))}")
    else:
        lines.append(f"<b>Amount:</b> {_amount_text(row.get('amount_value'), signed=True)}")
        if row.get("product_name"):
            lines.append(f"<b>Details:</b> {html.escape(str(row['product_name']))}")
    lines.append(f"<b>Date:</b> {html.escape(created)}")
    return "\n".join(lines)


async def _transaction_rows(services: ServiceContainer, user_id: int, page: int, page_size: int = 10) -> list[dict[str, Any]]:
    offset = max(0, page) * page_size
    cache_key = services.cache.key("transaction_history", user_id, page, page_size)
    cached = await services.cache.get_json(cache_key)
    if cached is not None:
        return cached
    table_flags = await services.db.fetchrow(
        """
        SELECT
          (to_regclass('public.spin_logs') IS NOT NULL) AS has_spin_logs,
          (to_regclass('public.coupon_redemptions') IS NOT NULL) AS has_coupon_redemptions,
          (to_regclass('public.balance_transactions') IS NOT NULL) AS has_balance_transactions
        """
    )
    balance_columns: set[str] = set()
    if table_flags and table_flags["has_balance_transactions"]:
        column_rows = await services.db.fetch(
            """
            SELECT column_name
            FROM information_schema.columns
            WHERE table_schema = 'public'
              AND table_name = 'balance_transactions'
            """
        )
        balance_columns = {str(row["column_name"]) for row in column_rows}
    selects = [
        """
            SELECT
                'topup'::text AS source,
                t.id AS item_id,
                t.purpose::text AS type_label,
                t.status::text AS status,
                t.amount::numeric AS amount_value,
                NULL::text AS value_text,
                t.method::text AS method,
                t.transaction_id::text AS transaction_id,
                NULL::text AS product_name,
                t.purpose::text AS purpose,
                t.created_at AS created_at
            FROM topups t
            WHERE t.user_id = $1
              AND t.purpose = 'balance'
              AND t.deleted_at IS NULL
        """,
        """
            SELECT
                'order'::text AS source,
                o.id AS item_id,
                'purchase'::text AS type_label,
                o.status::text AS status,
                o.total_amount::numeric AS amount_value,
                NULL::text AS value_text,
                COALESCE(o.payment_method, o.payment_source)::text AS method,
                NULL::text AS transaction_id,
                p.name::text AS product_name,
                NULL::text AS purpose,
                o.created_at AS created_at
            FROM orders o
            JOIN products p ON p.id = o.product_id
            WHERE o.user_id = $1
              AND o.deleted_at IS NULL
        """,
        """
            SELECT
                'ledger'::text AS source,
                tr.id AS item_id,
                tr.type::text AS type_label,
                'completed'::text AS status,
                tr.amount::numeric AS amount_value,
                NULL::text AS value_text,
                NULL::text AS method,
                NULL::text AS transaction_id,
                tr.description::text AS product_name,
                NULL::text AS purpose,
                tr.created_at AS created_at
            FROM transactions tr
            WHERE tr.user_id = $1
              AND tr.type NOT IN ('deposit', 'purchase')
              AND COALESCE(tr.reference_type, '') <> 'spin'
        """,
    ]
    if table_flags and table_flags["has_spin_logs"]:
        selects.append(
            """
            SELECT
                'spin'::text AS source,
                sl.id AS item_id,
                sl.reward_type::text AS type_label,
                'completed'::text AS status,
                NULL::numeric AS amount_value,
                sl.reward_value::text AS value_text,
                NULL::text AS method,
                NULL::text AS transaction_id,
                sl.reward_name::text AS product_name,
                NULL::text AS purpose,
                sl.created_at AS created_at
            FROM spin_logs sl
            WHERE sl.user_id = $1
              AND sl.reward_type <> 'none'
            """
        )
    if table_flags and table_flags["has_coupon_redemptions"]:
        selects.append(
            """
            SELECT
                'coupon'::text AS source,
                cr.id AS item_id,
                'coupon'::text AS type_label,
                'completed'::text AS status,
                cr.discount_amount::numeric AS amount_value,
                NULL::text AS value_text,
                NULL::text AS method,
                NULL::text AS transaction_id,
                COALESCE('Order #' || cr.order_id::text, 'Coupon discount')::text AS product_name,
                NULL::text AS purpose,
                cr.created_at AS created_at
            FROM coupon_redemptions cr
            WHERE cr.user_id = $1
            """
        )
    if {"id", "user_id", "amount", "created_at"}.issubset(balance_columns):
        type_expr = "bt.type::text" if "type" in balance_columns else "'admin_adjustment'::text"
        description_expr = "bt.description::text" if "description" in balance_columns else "'Balance transaction'::text"
        selects.append(
            f"""
            SELECT
                'ledger'::text AS source,
                bt.id AS item_id,
                COALESCE({type_expr}, 'admin_adjustment')::text AS type_label,
                'completed'::text AS status,
                COALESCE(bt.amount, 0)::numeric AS amount_value,
                NULL::text AS value_text,
                NULL::text AS method,
                NULL::text AS transaction_id,
                COALESCE({description_expr}, 'Balance transaction')::text AS product_name,
                NULL::text AS purpose,
                bt.created_at AS created_at
            FROM balance_transactions bt
            WHERE bt.user_id = $1
            """
        )
    query = (
        "WITH history AS (\n"
        + "\nUNION ALL\n".join(selects)
        + """
        )
        SELECT *
        FROM history
        ORDER BY created_at DESC, item_id DESC
        LIMIT $2 OFFSET $3
        """
    )
    rows = await services.db.fetch(
        query,
        user_id,
        page_size + 1,
        offset,
    )
    items = [dict(row) for row in rows]
    for item in items:
        if item.get("transaction_id"):
            item["transaction_id"] = _mask_txid(item["transaction_id"])
    await services.cache.set_json(cache_key, items, ttl=10)
    return items


async def _transaction_history_payload(services: ServiceContainer, db_user: dict, page: int) -> tuple[str, object]:
    page = max(0, int(page or 0))
    try:
        rows = await _transaction_rows(services, db_user["id"], page)
    except Exception:
        logger.exception("TRANSACTION_HISTORY_ERROR user_id=%s page=%s", db_user.get("id"), page)
        return (
            "<b>💳 TRANSACTION HISTORY</b>\n"
            f"{DIVIDER}\n\n"
            "Unable to load transaction history right now. Please try again.",
            transaction_history_keyboard(page, page > 0, False),
        )

    page_rows = rows[:10]
    has_next = len(rows) > 10
    if not page_rows and page > 0:
        return await _transaction_history_payload(services, db_user, 0)
    if not page_rows:
        return (
            "<b>💳 TRANSACTION HISTORY</b>\n"
            f"{DIVIDER}\n\n"
            "No transactions found yet.",
            transaction_history_empty_keyboard(),
        )
    cards = f"\n\n{DIVIDER}\n\n".join(_transaction_card(row) for row in page_rows)
    text = (
        "<b>💳 TRANSACTION HISTORY</b>\n"
        f"{DIVIDER}\n\n"
        f"<b>Page:</b> {page + 1}\n\n"
        f"{cards}"
    )
    return text, transaction_history_keyboard(page, page > 0, has_next)


@router.callback_query(MenuCallback.filter(F.action == "transactions"))
async def transaction_history_from_profile(callback: CallbackQuery, db_user: dict, services: ServiceContainer) -> None:
    await callback.answer()
    text, markup = await _transaction_history_payload(services, db_user, 0)
    await safe_edit_or_answer(callback.message, text, reply_markup=markup)


@router.callback_query(TransactionHistoryCallback.filter())
async def transaction_history_page(
    callback: CallbackQuery,
    callback_data: TransactionHistoryCallback,
    db_user: dict,
    services: ServiceContainer,
) -> None:
    await callback.answer()
    page = callback_data.page if callback_data.action == "page" else 0
    text, markup = await _transaction_history_payload(services, db_user, max(0, page))
    await safe_edit_or_answer(callback.message, text, reply_markup=markup)


async def _referral_text(db_user: dict, services: ServiceContainer) -> str:
    stats = await services.referrals.stats(db_user["id"])
    summary = stats["summary"]
    link = f"https://t.me/{services.settings.bot_username}?start={db_user['referral_code']}"
    total_referrals = int(summary.get("total_referrals") or 0)
    rewarded_referrals = int(summary.get("rewarded_referrals") or 0)
    earned = money(summary.get("earned_bonus"))
    available = money(db_user.get("balance"))
    return (
        "<b>🎁 ASTRO SHOP REFERRAL</b>\n"
        f"{DIVIDER}\n\n"
        "<b>✅ Status: ACTIVE</b>\n"
        "💰 <b>Earn 20% commission on purchases!</b>\n\n"
        "<b>📊 YOUR STATS:</b>\n"
        f"├ 👥 <b>Total Referrals:</b> <b>{total_referrals}</b>\n"
        f"├ 🛒 <b>Active Purchased:</b> <b>{rewarded_referrals}</b>\n"
        f"├ 💵 <b>Total Earned:</b> <b>${earned}</b>\n"
        f"└ 💰 <b>Available:</b> <b>${available}</b>\n\n"
        f"{DIVIDER}\n\n"
        "<b>🔗 Your Referral Link:</b>\n"
        f"<code>{html.escape(link)}</code>\n\n"
        "<b>📱 How it works:</b>\n\n"
        "1. Share your link\n"
        "2. Friend joins using your link\n"
        "3. When they purchase, you earn 20%\n"
        "4. Exchange to balance or withdraw\n\n"
        "💡 <b>Example:</b> Friend buys $5 → You get $1.00"
    )


async def _send_referral(message: Message, db_user: dict, services: ServiceContainer, *, edit: bool = False) -> None:
    text = await _referral_text(db_user, services)
    if edit:
        await _edit_or_answer(message, text, reply_markup=referral_keyboard())
    else:
        await message.answer(text, reply_markup=referral_keyboard())


@router.message(F.text.in_({"🎁 Referral", "🤝 Referral"}))
async def referral(message: Message, db_user: dict, services: ServiceContainer) -> None:
    await _send_referral(message, db_user, services)


@router.callback_query(MenuCallback.filter(F.action == "referral"))
async def referral_callback(callback: CallbackQuery, db_user: dict, services: ServiceContainer) -> None:
    await callback.answer()
    await _send_referral(callback.message, db_user, services, edit=True)


async def _about_text(services: ServiceContainer) -> str:
    text = await services.app_settings.get(
        "store.about_text",
        "ASTRO SHOP is a premium digital product marketplace.\n\n"
        "🛡 Secure Payments\n"
        "⚡ Fast Delivery\n"
        "🎧 24/7 Support\n"
        "🔥 Premium Products\n\n"
        "Need help? Contact support anytime.",
    )
    return (
        "<b>ℹ️ About ASTRO SHOP</b>\n"
        f"{DIVIDER}\n\n"
        f"{html.escape(str(text))}"
    )


async def _send_about(message: Message, services: ServiceContainer, *, edit: bool = False) -> None:
    text = await _about_text(services)
    if edit:
        await _edit_or_answer(message, text, reply_markup=back_to_shop_keyboard())
    else:
        await message.answer(text, reply_markup=back_to_shop_keyboard())


@router.message(F.text == "ℹ️ About")
async def about(message: Message, services: ServiceContainer) -> None:
    await _send_about(message, services)


@router.callback_query(MenuCallback.filter(F.action == "about"))
async def about_callback(callback: CallbackQuery, services: ServiceContainer) -> None:
    await callback.answer()
    await _send_about(callback.message, services, edit=True)
