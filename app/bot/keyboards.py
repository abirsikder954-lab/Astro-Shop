from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

from aiogram.types import CopyTextButton, InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from app.bot.callbacks import (
    AdminMenuCallback,
    AdminDepositCallback,
    CategoryCallback,
    CheckoutCallback,
    CheckoutMethodCallback,
    DepositActionCallback,
    DepositAmountCallback,
    DepositCopyCallback,
    DepositMethodCallback,
    MenuCallback,
    OrderCallback,
    ProductCallback,
    ResellerCallback,
    SpinRewardCallback,
    StarsCallback,
    TicketCallback,
    TransactionHistoryCallback,
)


def _money(value: Any) -> Decimal:
    try:
        return Decimal(str(value or "0")).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return Decimal("0.00")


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


def _product_button_text(name: Any) -> str:
    return f"🛒 {str(name).upper()}"


def _buy_plan_button_text(label: Any, price: Any) -> str:
    return f"🛒 Buy {label} - ${_money(price)}"


def _currency_amount(amount: Decimal, currency: str) -> str:
    currency = (currency or "USD").upper()
    if currency == "BDT":
        return f"৳{amount}"
    if currency == "INR":
        return f"₹{amount}"
    if currency == "IDR":
        return f"Rp{amount}"
    if currency == "USD":
        return f"${amount}"
    return f"{amount} {currency}"


def _payment_label(method: dict[str, Any], amount_usd: Decimal | None) -> str:
    name = str(method.get("name") or "Payment")
    emoji = str(method.get("emoji") or "💳")
    if amount_usd is None:
        return f"{emoji} {name}"
    rate = _money(method.get("exchange_rate") or "1")
    currency = str(method.get("currency") or "USD").upper()
    converted = (amount_usd * rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return f"{emoji} {name} - {_currency_amount(converted, currency)}"


def main_menu(show_reseller: bool = False, labels: dict[str, str] | None = None) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    labels = labels or {}
    builder.button(text=labels.get("shop", "🛍 Shop Now"), callback_data=MenuCallback(action="shop"))
    builder.button(text=labels.get("orders", "📦 My Orders"), callback_data=MenuCallback(action="orders"))
    builder.button(text=labels.get("profile", "👤 Profile"), callback_data=MenuCallback(action="profile"))
    builder.button(text=labels.get("balance", "💰 Add Balance"), callback_data=MenuCallback(action="add_balance"))
    builder.button(text=labels.get("referral", "🎁 Referral"), callback_data=MenuCallback(action="referral"))
    builder.button(text=labels.get("spin", "🎰 Lucky Spin"), callback_data=MenuCallback(action="spin"))
    builder.button(text=labels.get("support", "🎫 Support Center"), callback_data=MenuCallback(action="support"))
    builder.button(text=labels.get("about", "ℹ️ About"), callback_data=MenuCallback(action="about"))
    if show_reseller:
        builder.button(text=labels.get("reseller", "🤝 Reseller Dashboard"), callback_data=ResellerCallback(action="dashboard", id=0, page=1))
        builder.adjust(1, 2, 2, 1, 1, 1, 1)
    else:
        builder.adjust(1, 2, 2, 1, 1, 1)
    return builder.as_markup()


def back_to_menu_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="🔙 Back", callback_data=MenuCallback(action="home"))
    builder.adjust(1)
    return builder.as_markup()


def back_to_shop_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="🔙 Back", callback_data=MenuCallback(action="home"))
    builder.adjust(1)
    return builder.as_markup()


def back_to_orders_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="🔙 Back", callback_data=OrderCallback(action="list", id=0))
    return builder.as_markup()


def categories_keyboard(categories: list[dict[str, Any]], include_general: bool = False) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for category in categories:
        builder.button(
            text=f"📂 {category['name']}",
            callback_data=CategoryCallback(action="open", id=category["id"]),
        )
    if include_general:
        builder.button(text="📂 General", callback_data=CategoryCallback(action="general", id=0))
    builder.button(text="🔙 Back", callback_data=MenuCallback(action="home"))
    builder.adjust(1)
    return builder.as_markup()


def products_keyboard(products: list[dict[str, Any]], category_id: int | None = None) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    seen: set[str] = set()
    for product in products:
        key = str(product.get("name") or "").strip().lower()
        if key in seen:
            continue
        seen.add(key)
        builder.button(
            text=_product_button_text(product["name"]),
            callback_data=ProductCallback(action="detail", id=product["id"]),
        )
    if category_id is not None:
        builder.button(text="🔙 Back", callback_data=CategoryCallback(action="categories", id=0))
    else:
        builder.button(text="🔙 Back", callback_data=MenuCallback(action="home"))
    builder.adjust(1)
    return builder.as_markup()


def product_plan_keyboard(plans: list[dict[str, Any]], product_id: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for plan in plans:
        label = str(plan.get("variant_name") or _duration_label(plan.get("duration_days")))
        action = "buy" if int(plan.get("stock_count") or 0) > 0 else "soldout"
        builder.button(
            text=_buy_plan_button_text(label, plan.get("price")),
            callback_data=ProductCallback(action=action, id=plan["id"]),
        )
    builder.button(text="🔙 Back to Products", callback_data=ProductCallback(action="list", id=0))
    builder.adjust(1)
    return builder.as_markup()


def product_card_keyboard(product_id: int, in_stock: bool) -> InlineKeyboardMarkup:
    return product_plan_keyboard([{"id": product_id, "duration_days": None, "price": 0}], product_id) if in_stock else products_keyboard([])


def product_detail_keyboard(product_id: int, in_stock: bool) -> InlineKeyboardMarkup:
    return product_card_keyboard(product_id, in_stock)


def checkout_payment_keyboard(
    product_id: int,
    methods: list[dict[str, Any]] | None = None,
    amount_usd: Decimal | None = None,
    stars_enabled: bool = False,
) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for method in methods or []:
        builder.button(
            text=_payment_label(method, amount_usd),
            callback_data=CheckoutMethodCallback(id=method["id"]),
        )
    if stars_enabled:
        builder.button(
            text="⭐ Telegram Stars Pay",
            callback_data=CheckoutCallback(action="stars", id=product_id),
        )
    builder.button(text=f"💰 Pay with Balance - ${_money(amount_usd)}", callback_data=CheckoutCallback(action="balance", id=product_id))
    builder.button(text="🎟 Have a Coupon Code?", callback_data=CheckoutCallback(action="coupon", id=product_id))
    builder.button(text="🔙 Back", callback_data=CheckoutCallback(action="back", id=product_id))
    builder.adjust(1)
    return builder.as_markup()


def balance_confirm_keyboard(product_id: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="✅ Confirm Purchase", callback_data=CheckoutCallback(action="confirm_balance", id=product_id))
    builder.button(text="🔙 Cancel", callback_data=CheckoutCallback(action="back_payment", id=product_id))
    builder.adjust(1)
    return builder.as_markup()


def stars_invoice_cancel_keyboard(order_id: int, stars_amount: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=f"Pay ⭐ {int(stars_amount)}", pay=True)],
            [
                InlineKeyboardButton(
                    text="❌ Cancel Stars Payment",
                    callback_data=StarsCallback(action="cancel", id=order_id).pack(),
                )
            ],
        ]
    )


def stars_balance_invoice_cancel_keyboard(topup_id: int, stars_amount: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=f"Pay ⭐ {int(stars_amount)}", pay=True)],
            [
                InlineKeyboardButton(
                    text="❌ Cancel Stars Payment",
                    callback_data=StarsCallback(action="cancel_balance", id=topup_id).pack(),
                )
            ],
        ]
    )


def stars_balance_cancelled_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="⬅️ Back to Add Balance", callback_data=DepositActionCallback(action="start"))
    builder.button(text="🏠 Main Menu", callback_data=MenuCallback(action="home"))
    builder.adjust(1)
    return builder.as_markup()


def stars_cancelled_keyboard(product_id: int, *, reseller: bool = False) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    if reseller:
        builder.button(
            text="⬅️ Back to Payment Methods",
            callback_data=ResellerCallback(action="buy", id=product_id, page=1),
        )
    else:
        builder.button(
            text="⬅️ Back to Payment Methods",
            callback_data=ProductCallback(action="buy", id=product_id),
        )
    builder.button(text="🏠 Main Menu", callback_data=MenuCallback(action="home"))
    builder.adjust(1)
    return builder.as_markup()


def checkout_methods_keyboard(methods: list[dict[str, Any]]) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for method in methods:
        builder.button(
            text=f"{method.get('emoji') or '💳'} {method['name']}",
            callback_data=CheckoutMethodCallback(id=method["id"]),
        )
    builder.button(text="🔙 Back", callback_data=CheckoutCallback(action="back_payment", id=0))
    builder.adjust(1)
    return builder.as_markup()


def insufficient_balance_keyboard(product_id: int | None = None) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="💰 Add Balance", callback_data=MenuCallback(action="add_balance"))
    if product_id:
        builder.button(text="🔙 Back", callback_data=ProductCallback(action="detail", id=product_id))
    else:
        builder.button(text="🔙 Back", callback_data=MenuCallback(action="shop"))
    builder.adjust(1)
    return builder.as_markup()


def purchase_success_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="🛒 Shop More", callback_data=MenuCallback(action="shop"))
    builder.button(text="📦 My Orders", callback_data=MenuCallback(action="orders"))
    builder.button(text="🔙 Back", callback_data=MenuCallback(action="home"))
    builder.adjust(1)
    return builder.as_markup()


def reseller_purchase_success_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="🛒 Shop Now", callback_data=ResellerCallback(action="list", id=0, page=1))
    builder.button(text="📦 My Orders", callback_data=ResellerCallback(action="orders", id=0, page=1))
    builder.button(text="⬅️ Reseller Dashboard", callback_data=ResellerCallback(action="dashboard", id=0, page=1))
    builder.adjust(2, 1)
    return builder.as_markup()


def deposit_amount_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for amount in ("1", "5", "10", "15", "20"):
        builder.button(text=f"💵 ${amount}", callback_data=DepositAmountCallback(amount=amount))
    builder.button(text="✏️ Custom Amount", callback_data=DepositActionCallback(action="custom_amount"))
    builder.button(text="🔙 Back to Menu", callback_data=MenuCallback(action="home"))
    builder.adjust(2, 2, 1, 1, 1)
    return builder.as_markup()


def deposit_methods_keyboard(
    methods: list[dict[str, Any]],
    *,
    stars_enabled: bool = False,
) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    if stars_enabled:
        builder.button(
            text="⭐ Telegram Stars Pay",
            callback_data=StarsCallback(action="balance", id=0),
        )
    for method in methods:
        builder.button(
            text=f"{method.get('emoji') or '💳'} {method['name']}",
            callback_data=DepositMethodCallback(id=method["id"]),
        )
    builder.button(text="🔙 Back", callback_data=DepositActionCallback(action="back_amount"))
    builder.adjust(1)
    return builder.as_markup()


def _payment_address_label(method_name: str) -> str:
    name = method_name.lower()
    if "binance" in name:
        return "📋 Copy Binance Pay ID"
    if "bkash" in name:
        return "📋 Copy bKash Number"
    if "nagad" in name:
        return "📋 Copy Nagad Number"
    if "rocket" in name:
        return "📋 Copy Rocket Number"
    if "upi" in name or "paytm" in name:
        return "📋 Copy UPI ID"
    if "usdt" in name or "trc20" in name or "bep20" in name:
        return "📋 Copy Wallet Address"
    return "📋 Copy"


def _copy_address_button(address: str, fallback_method_id: int, method_name: str = "") -> InlineKeyboardButton:
    label = _payment_address_label(method_name)
    if address.strip():
        return InlineKeyboardButton(
            text=label,
            copy_text=CopyTextButton(text=address.strip()),
        )
    return InlineKeyboardButton(
        text=label,
        callback_data=DepositCopyCallback(id=fallback_method_id).pack(),
    )


def deposit_instruction_keyboard(method_id: int, address: str = "", method_name: str = "") -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.add(_copy_address_button(address, method_id, method_name))
    builder.button(text="✅ I’ve Paid — Verify Now", callback_data=DepositActionCallback(action="paid"))
    builder.button(text="❌ Cancel Payment", callback_data=DepositActionCallback(action="cancel"))
    builder.adjust(1)
    return builder.as_markup()


def deposit_proof_keyboard(required: bool = False) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="📤 Upload Screenshot", callback_data=DepositActionCallback(action="upload_screenshot"))
    if not required:
        builder.button(text="⏭ Skip For Now", callback_data=DepositActionCallback(action="skip_screenshot"))
    builder.button(text="🔙 Back", callback_data=DepositActionCallback(action="paid"))
    builder.adjust(1)
    return builder.as_markup()


def checkout_proof_keyboard(required: bool = False) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="📤 Upload Screenshot", callback_data=CheckoutCallback(action="upload_screenshot", id=0))
    if not required:
        builder.button(text="⏭ Skip For Now", callback_data=CheckoutCallback(action="skip_screenshot", id=0))
    builder.button(text="🔙 Back", callback_data=CheckoutCallback(action="paid", id=0))
    builder.adjust(1)
    return builder.as_markup()


def direct_payment_instruction_keyboard(method_id: int, address: str = "", method_name: str = "") -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.add(_copy_address_button(address, method_id, method_name))
    builder.button(text="✅ I’ve Paid — Verify Now", callback_data=CheckoutCallback(action="paid", id=method_id))
    builder.button(text="❌ Cancel Order", callback_data=CheckoutCallback(action="cancel_direct", id=0))
    builder.adjust(1)
    return builder.as_markup()


def deposit_copy_keyboard(method_id: int, address: str = "") -> InlineKeyboardMarkup:
    return direct_payment_instruction_keyboard(method_id, address)


def deposit_submitted_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="📂 Deposit History", callback_data=MenuCallback(action="deposit_history"))
    builder.button(text="🏠 Main Menu", callback_data=MenuCallback(action="home"))
    builder.adjust(1)
    return builder.as_markup()


def payment_submitted_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="📂 My Orders", callback_data=MenuCallback(action="orders"))
    builder.button(text="🏠 Main Menu", callback_data=MenuCallback(action="home"))
    builder.adjust(1)
    return builder.as_markup()


def duplicate_txid_same_user_keyboard(flow: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    if flow == "add_balance":
        builder.button(text="💰 Add Balance", callback_data=MenuCallback(action="add_balance"))
    else:
        builder.button(text="📦 My Orders", callback_data=MenuCallback(action="orders"))
    builder.button(text="🎧 Support", callback_data=MenuCallback(action="support"))
    builder.button(text="🏠 Home", callback_data=MenuCallback(action="home"))
    builder.adjust(1)
    return builder.as_markup()


def duplicate_txid_used_keyboard(flow: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(
        text="🔁 Try Again",
        callback_data=MenuCallback(action="add_balance" if flow == "add_balance" else "shop"),
    )
    builder.button(text="🎧 Support", callback_data=MenuCallback(action="support"))
    builder.button(text="🏠 Home", callback_data=MenuCallback(action="home"))
    builder.adjust(1)
    return builder.as_markup()


def payment_session_cancelled_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="🛍 Shop Now", callback_data=MenuCallback(action="shop"))
    builder.button(text="💰 Add Balance", callback_data=MenuCallback(action="add_balance"))
    builder.button(text="🏠 Home", callback_data=MenuCallback(action="home"))
    builder.adjust(1)
    return builder.as_markup()


def admin_rejection_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="🎧 Support Center", callback_data=MenuCallback(action="support"))
    builder.button(text="🏠 Home", callback_data=MenuCallback(action="home"))
    builder.adjust(1)
    return builder.as_markup()


def profile_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="📜 Transaction History", callback_data=MenuCallback(action="transactions"))
    builder.button(text="🔙 Back", callback_data=MenuCallback(action="home"))
    builder.adjust(1)
    return builder.as_markup()


def transaction_history_keyboard(page: int, has_prev: bool, has_next: bool) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    page = max(0, int(page))
    if has_prev:
        builder.button(text="⬅️ Prev", callback_data=TransactionHistoryCallback(action="page", page=page - 1))
    if has_next:
        builder.button(text="➡️ Next", callback_data=TransactionHistoryCallback(action="page", page=page + 1))
    builder.button(text="👤 Profile", callback_data=MenuCallback(action="profile"))
    builder.button(text="🏠 Home", callback_data=MenuCallback(action="home"))
    if has_prev and has_next:
        builder.adjust(2, 2)
    else:
        builder.adjust(1)
    return builder.as_markup()


def transaction_history_empty_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="💰 Add Balance", callback_data=MenuCallback(action="add_balance"))
    builder.button(text="🛍 Shop Now", callback_data=MenuCallback(action="shop"))
    builder.button(text="🏠 Home", callback_data=MenuCallback(action="home"))
    builder.adjust(1)
    return builder.as_markup()


def referral_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="💸 Withdraw", callback_data=MenuCallback(action="withdraw"))
    builder.button(text="💰 View Balance", callback_data=MenuCallback(action="profile"))
    builder.button(text="🔙 Back", callback_data=MenuCallback(action="home"))
    builder.adjust(1)
    return builder.as_markup()


def admin_deposit_keyboard(topup_id: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="✅ Approve", callback_data=AdminDepositCallback(action="approve", id=topup_id))
    builder.button(text="❌ Reject", callback_data=AdminDepositCallback(action="reject", id=topup_id))
    builder.adjust(2)
    return builder.as_markup()


def orders_keyboard(orders: list[dict[str, Any]]) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for order in orders[:8]:
        builder.button(
            text=f"📦 {order['product_name']} - {order['status']}",
            callback_data=OrderCallback(action="detail", id=order["id"]),
        )
    builder.button(text="📤 Export Completed CSV", callback_data=OrderCallback(action="export_csv", id=0))
    builder.button(text="📤 Export Completed PDF", callback_data=OrderCallback(action="export_pdf", id=0))
    builder.button(text="🔙 Back", callback_data=MenuCallback(action="home"))
    builder.adjust(1)
    return builder.as_markup()


def single_order_keyboard(order_id: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="🔑 View Key", callback_data=OrderCallback(action="detail", id=order_id))
    builder.adjust(1)
    return builder.as_markup()


def order_detail_keyboard(order_id: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="Copy Key", callback_data=OrderCallback(action="detail", id=order_id))
    builder.button(text="Review", callback_data=OrderCallback(action="review", id=order_id))
    builder.button(text="Back", callback_data=OrderCallback(action="list", id=0))
    builder.adjust(1)
    return builder.as_markup()


def support_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="💳 Deposit Issue", callback_data=TicketCallback(action="deposit_issue", id=0))
    builder.button(text="📦 Order Issue", callback_data=TicketCallback(action="order_issue", id=0))
    builder.button(text="📂 My Tickets", callback_data=TicketCallback(action="list", id=0))
    builder.button(text="🔙 Back", callback_data=MenuCallback(action="home"))
    builder.adjust(1)
    return builder.as_markup()


def support_transactions_keyboard(kind: str, rows: list[dict[str, Any]]) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    prefix = "DEP" if kind == "deposit" else "ORD"
    icon = "🧾" if kind == "deposit" else "🆔"
    action = "deposit_select" if kind == "deposit" else "order_select"
    manual_action = "deposit_manual" if kind == "deposit" else "order_manual"
    for item in rows[:10]:
        label = str(item.get("reference_code") or f"{prefix}-{int(item['id']):04d}")
        builder.button(text=f"{icon} {label}", callback_data=TicketCallback(action=action, id=item["id"]))
    builder.button(text=f"✍️ Enter {prefix} ID", callback_data=TicketCallback(action=manual_action, id=0))
    builder.button(text="🔙 Back", callback_data=TicketCallback(action="open", id=0))
    builder.adjust(1)
    return builder.as_markup()


def ticket_cancel_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="🔙 Cancel", callback_data=TicketCallback(action="cancel", id=0))
    builder.adjust(1)
    return builder.as_markup()


def tickets_keyboard(tickets: list[dict[str, Any]]) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for ticket in tickets:
        builder.button(
            text=f"🎫 #{ticket['id']} {ticket['subject']} - {ticket['status']}",
            callback_data=TicketCallback(action="view", id=ticket["id"]),
        )
    builder.button(text="🎫 Open Support Ticket", callback_data=TicketCallback(action="open", id=0))
    builder.button(text="🔙 Back", callback_data=MenuCallback(action="home"))
    builder.adjust(1)
    return builder.as_markup()


def ticket_view_keyboard(ticket_id: int, is_closed: bool) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    if not is_closed:
        builder.button(text="✍️ Reply", callback_data=TicketCallback(action="reply", id=ticket_id))
    builder.button(text="📂 My Tickets", callback_data=TicketCallback(action="list", id=0))
    builder.button(text="🔙 Back", callback_data=MenuCallback(action="home"))
    builder.adjust(1)
    return builder.as_markup()


def spin_keyboard(can_spin: bool = True) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    if can_spin:
        builder.button(text="🎰 Spin Now", callback_data=SpinRewardCallback(action="spin", id=0))
    builder.button(text="📜 Spin History", callback_data=SpinRewardCallback(action="history", id=0))
    builder.button(text="🔙 Back", callback_data=MenuCallback(action="home"))
    builder.adjust(1)
    return builder.as_markup()


def admin_menu_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="📊 Overview", callback_data=AdminMenuCallback(action="overview", id=0, page=1))
    builder.button(text="📦 Manage Products", callback_data=AdminMenuCallback(action="products", id=0, page=1))
    builder.button(text="📥 Manage Stock", callback_data=AdminMenuCallback(action="stock_products", id=0, page=1))
    builder.button(text="💰 Revenue", callback_data=AdminMenuCallback(action="revenue", id=0, page=1))
    builder.button(text="✅ Completed Orders", callback_data=AdminMenuCallback(action="orders", id=0, page=1))
    builder.button(text="🤝 Reseller Management", callback_data=AdminMenuCallback(action="resellers", id=0, page=1))
    builder.button(text="⚙️ Maintenance Mode", callback_data=AdminMenuCallback(action="maintenance", id=0, page=1))
    builder.button(text="📢 Broadcast", callback_data=AdminMenuCallback(action="broadcast", id=0, page=1))
    builder.button(text="⚙️ Settings", callback_data=AdminMenuCallback(action="settings", id=0, page=1))
    builder.button(text="🏠 User Menu", callback_data=MenuCallback(action="home"))
    builder.adjust(1)
    return builder.as_markup()


def admin_back_keyboard(action: str = "menu", *, id: int = 0, page: int = 1) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="🔙 Back", callback_data=AdminMenuCallback(action=action, id=id, page=page))
    return builder.as_markup()


def admin_maintenance_keyboard(enabled: bool) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(
        text="🟢 Enable" if not enabled else "🟢 Enabled",
        callback_data=AdminMenuCallback(action="maintenance_on", id=0, page=1),
    )
    builder.button(
        text="🔴 Disable" if enabled else "🔴 Disabled",
        callback_data=AdminMenuCallback(action="maintenance_off", id=0, page=1),
    )
    builder.button(text="🔙 Back", callback_data=AdminMenuCallback(action="menu", id=0, page=1))
    builder.adjust(2, 1)
    return builder.as_markup()


def admin_broadcast_confirm_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="✅ Send Broadcast", callback_data=AdminMenuCallback(action="broadcast_confirm", id=0, page=1))
    builder.button(text="❌ Cancel", callback_data=AdminMenuCallback(action="broadcast_cancel", id=0, page=1))
    builder.adjust(1)
    return builder.as_markup()


def admin_broadcast_progress_keyboard(broadcast_id: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(
        text="🔄 Refresh Progress",
        callback_data=AdminMenuCallback(action="broadcast_progress", id=broadcast_id, page=1),
    )
    builder.button(text="🔙 Admin Menu", callback_data=AdminMenuCallback(action="menu", id=0, page=1))
    builder.adjust(1)
    return builder.as_markup()


def admin_products_keyboard(products: list[dict[str, Any]], page: int, pages: int, *, stock_mode: bool = False) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    action = "stock_product" if stock_mode else "product"
    for product in products:
        label = str(product.get("variant_name") or _duration_label(product.get("duration_days")))
        builder.button(
            text=f"📦 {product['name']} — {label}",
            callback_data=AdminMenuCallback(action=action, id=product["id"], page=page),
        )
    if not stock_mode:
        builder.button(text="🔎 Search Product", callback_data=AdminMenuCallback(action="product_search", id=0, page=1))
    list_action = "stock_products" if stock_mode else "products"
    if page > 1:
        builder.button(text="⬅️ Previous", callback_data=AdminMenuCallback(action=list_action, id=0, page=page - 1))
    if page < pages:
        builder.button(text="➡️ Next", callback_data=AdminMenuCallback(action=list_action, id=0, page=page + 1))
    builder.button(text="🔙 Admin Menu", callback_data=AdminMenuCallback(action="menu", id=0, page=1))
    builder.adjust(1)
    return builder.as_markup()


def admin_product_detail_keyboard(product: dict[str, Any], page: int = 1) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(
        text="🔴 Disable" if product.get("is_active") else "🟢 Enable",
        callback_data=AdminMenuCallback(action="toggle_product", id=product["id"], page=page),
    )
    builder.button(text="📥 Manage Stock", callback_data=AdminMenuCallback(action="stock_product", id=product["id"], page=page))
    builder.button(text="🔙 Products", callback_data=AdminMenuCallback(action="products", id=0, page=page))
    builder.adjust(1)
    return builder.as_markup()


def admin_stock_keyboard(product_id: int, items: list[dict[str, Any]], page: int, pages: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="📥 Add Stock", callback_data=AdminMenuCallback(action="add_stock", id=product_id, page=page))
    for item in items:
        if item.get("status") == "available":
            builder.button(
                text=f"🗑 Delete #{item['id']}",
                callback_data=AdminMenuCallback(action="delete_stock", id=item["id"], page=page),
            )
    if page > 1:
        builder.button(text="⬅️ Previous", callback_data=AdminMenuCallback(action="stock_page", id=product_id, page=page - 1))
    if page < pages:
        builder.button(text="➡️ Next", callback_data=AdminMenuCallback(action="stock_page", id=product_id, page=page + 1))
    builder.button(text="🔙 Products", callback_data=AdminMenuCallback(action="stock_products", id=0, page=1))
    builder.adjust(1)
    return builder.as_markup()


def admin_orders_keyboard(orders: list[dict[str, Any]], page: int, pages: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for order in orders:
        builder.button(
            text=f"📦 {order['product_name']} - {order['status']}",
            callback_data=AdminMenuCallback(action="order", id=order["id"], page=page),
        )
    builder.button(text="🔎 Search Order", callback_data=AdminMenuCallback(action="order_search", id=0, page=page))
    if page > 1:
        builder.button(text="⬅️ Previous", callback_data=AdminMenuCallback(action="orders", id=0, page=page - 1))
    if page < pages:
        builder.button(text="➡️ Next", callback_data=AdminMenuCallback(action="orders", id=0, page=page + 1))
    builder.button(text="🔙 Admin Menu", callback_data=AdminMenuCallback(action="menu", id=0, page=1))
    builder.adjust(1)
    return builder.as_markup()


def admin_reseller_keyboard(enabled: bool) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(
        text="🌐 Global OFF" if enabled else "🌐 Global ON",
        callback_data=AdminMenuCallback(action="reseller_toggle", id=0, page=1),
    )
    builder.button(text="➕ Add Reseller", callback_data=AdminMenuCallback(action="reseller_add", id=0, page=1))
    builder.button(text="👤 Reseller Users", callback_data=AdminMenuCallback(action="reseller_users", id=0, page=1))
    builder.button(text="🚫 Ban Reseller", callback_data=AdminMenuCallback(action="reseller_ban_list", id=0, page=1))
    builder.button(text="✅ Unban Reseller", callback_data=AdminMenuCallback(action="reseller_unban_list", id=0, page=1))
    builder.button(text="💸 Set Reseller Price", callback_data=AdminMenuCallback(action="reseller_price", id=0, page=1))
    builder.button(text="📋 Reseller Prices", callback_data=AdminMenuCallback(action="reseller_prices", id=0, page=1))
    builder.button(text="💎 Custom Prices", callback_data=AdminMenuCallback(action="reseller_custom_menu", id=0, page=1))
    builder.button(text="🔙 Admin Menu", callback_data=AdminMenuCallback(action="menu", id=0, page=1))
    builder.adjust(1)
    return builder.as_markup()


def admin_reseller_users_keyboard(
    users: list[dict[str, Any]],
    page: int,
    pages: int,
    list_action: str = "reseller_users",
) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for item in users:
        builder.button(
            text=f"{'🔴 Disable' if item['is_active'] else '🟢 Enable'} {item['telegram_id']}",
            callback_data=AdminMenuCallback(
                action="reseller_user_disable" if item["is_active"] else "reseller_user_enable",
                id=item["id"],
                page=page,
            ),
        )
        builder.button(
            text=f"{'✅ Unban' if item.get('is_banned') else '🚫 Ban'} {item['telegram_id']}",
            callback_data=AdminMenuCallback(
                action="reseller_user_unban" if item.get("is_banned") else "reseller_user_ban",
                id=item["id"],
                page=page,
            ),
        )
        builder.button(
            text=f"🗑 Remove {item['telegram_id']}",
            callback_data=AdminMenuCallback(action="reseller_user_remove", id=item["id"], page=page),
        )
    if page > 1:
        builder.button(text="⬅️ Previous", callback_data=AdminMenuCallback(action=list_action, id=0, page=page - 1))
    if page < pages:
        builder.button(text="➡️ Next", callback_data=AdminMenuCallback(action=list_action, id=0, page=page + 1))
    builder.button(text="🔙 Reseller Management", callback_data=AdminMenuCallback(action="resellers", id=0, page=1))
    builder.adjust(1)
    return builder.as_markup()


def admin_reseller_price_products_keyboard(products: list[dict[str, Any]], page: int, pages: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for product in products:
        label = str(product.get("variant_name") or _duration_label(product.get("duration_days")))
        builder.button(
            text=f"💸 {product['name']} — {label}",
            callback_data=AdminMenuCallback(action="reseller_price_set", id=product["id"], page=page),
        )
    if page > 1:
        builder.button(text="⬅️ Previous", callback_data=AdminMenuCallback(action="reseller_price", id=0, page=page - 1))
    if page < pages:
        builder.button(text="➡️ Next", callback_data=AdminMenuCallback(action="reseller_price", id=0, page=page + 1))
    builder.button(text="🔙 Reseller Management", callback_data=AdminMenuCallback(action="resellers", id=0, page=1))
    builder.adjust(1)
    return builder.as_markup()


def admin_reseller_prices_keyboard(items: list[dict[str, Any]], page: int, pages: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for item in items:
        builder.button(
            text=f"{'🔴 Disable' if item['is_active'] else '🟢 Enable'} #{item['id']}",
            callback_data=AdminMenuCallback(action="reseller_price_toggle", id=item["id"], page=page),
        )
    if page > 1:
        builder.button(text="⬅️ Previous", callback_data=AdminMenuCallback(action="reseller_prices", id=0, page=page - 1))
    if page < pages:
        builder.button(text="➡️ Next", callback_data=AdminMenuCallback(action="reseller_prices", id=0, page=page + 1))
    builder.button(text="🔙 Reseller Management", callback_data=AdminMenuCallback(action="resellers", id=0, page=1))
    builder.adjust(1)
    return builder.as_markup()


def admin_reseller_custom_menu_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="➕ Add Custom Price", callback_data=AdminMenuCallback(action="reseller_custom_add", id=0, page=1))
    builder.button(text="📋 List Custom Prices", callback_data=AdminMenuCallback(action="reseller_custom_prices", id=0, page=1))
    builder.button(text="🔙 Reseller Management", callback_data=AdminMenuCallback(action="resellers", id=0, page=1))
    builder.adjust(1)
    return builder.as_markup()


def admin_reseller_custom_products_keyboard(
    products: list[dict[str, Any]],
    page: int,
    pages: int,
) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for product in products:
        label = str(product.get("variant_name") or _duration_label(product.get("duration_days")))
        builder.button(
            text=f"💎 {product['name']} — {label}",
            callback_data=AdminMenuCallback(action="reseller_custom_product", id=product["id"], page=page),
        )
    if page > 1:
        builder.button(text="⬅️ Previous", callback_data=AdminMenuCallback(action="reseller_custom_products", id=0, page=page - 1))
    if page < pages:
        builder.button(text="➡️ Next", callback_data=AdminMenuCallback(action="reseller_custom_products", id=0, page=page + 1))
    builder.button(text="🔙 Custom Prices", callback_data=AdminMenuCallback(action="reseller_custom_menu", id=0, page=1))
    builder.adjust(1)
    return builder.as_markup()


def admin_reseller_custom_prices_keyboard(
    items: list[dict[str, Any]],
    page: int,
    pages: int,
) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for item in items:
        builder.button(
            text=f"✏️ Edit #{item['id']}",
            callback_data=AdminMenuCallback(action="reseller_custom_edit", id=item["id"], page=page),
        )
        builder.button(
            text=f"{'🔴 Disable' if item['is_active'] else '🟢 Enable'} #{item['id']}",
            callback_data=AdminMenuCallback(action="reseller_custom_toggle", id=item["id"], page=page),
        )
        builder.button(
            text=f"🗑 Delete #{item['id']}",
            callback_data=AdminMenuCallback(action="reseller_custom_delete", id=item["id"], page=page),
        )
    if page > 1:
        builder.button(text="⬅️ Previous", callback_data=AdminMenuCallback(action="reseller_custom_prices", id=0, page=page - 1))
    if page < pages:
        builder.button(text="➡️ Next", callback_data=AdminMenuCallback(action="reseller_custom_prices", id=0, page=page + 1))
    builder.button(text="🔙 Custom Prices", callback_data=AdminMenuCallback(action="reseller_custom_menu", id=0, page=1))
    builder.adjust(1)
    return builder.as_markup()


def admin_reseller_custom_delete_confirm_keyboard(custom_price_id: int, page: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(
        text="✅ Confirm Delete",
        callback_data=AdminMenuCallback(action="reseller_custom_delete_confirm", id=custom_price_id, page=page),
    )
    builder.button(text="🔙 Cancel", callback_data=AdminMenuCallback(action="reseller_custom_prices", id=0, page=page))
    builder.adjust(1)
    return builder.as_markup()


def admin_reseller_remove_confirm_keyboard(reseller_user_id: int, page: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(
        text="✅ Confirm Remove",
        callback_data=AdminMenuCallback(action="reseller_user_remove_confirm", id=reseller_user_id, page=page),
    )
    builder.button(text="🔙 Cancel", callback_data=AdminMenuCallback(action="reseller_users", id=0, page=page))
    builder.adjust(1)
    return builder.as_markup()


def reseller_products_keyboard(items: list[dict[str, Any]], page: int, pages: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for item in items:
        builder.button(
            text=_product_button_text(item["name"]),
            callback_data=ResellerCallback(action="product", id=item["id"], page=page),
        )
    if page > 1:
        builder.button(text="⬅️ Previous", callback_data=ResellerCallback(action="list", id=0, page=page - 1))
    if page < pages:
        builder.button(text="➡️ Next", callback_data=ResellerCallback(action="list", id=0, page=page + 1))
    builder.button(text="⬅️ Reseller Dashboard", callback_data=ResellerCallback(action="dashboard", id=0, page=1))
    if page > 1 and page < pages:
        builder.adjust(*([1] * len(items)), 2, 1)
    else:
        builder.adjust(1)
    return builder.as_markup()


def reseller_product_plans_keyboard(
    plans: list[dict[str, Any]],
    representative_id: int,
    page: int,
) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for plan in plans:
        label = str(plan.get("variant_name") or _duration_label(plan.get("duration_days")))
        action = "buy" if int(plan.get("stock_count") or 0) > 0 else "soldout"
        builder.button(
            text=_buy_plan_button_text(label, plan.get("price")),
            callback_data=ResellerCallback(action=action, id=plan["id"], page=page),
        )
    builder.button(text="⬅️ Back to Products", callback_data=ResellerCallback(action="list", id=representative_id, page=page))
    builder.adjust(1)
    return builder.as_markup()


def reseller_dashboard_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="🛒 Shop Now", callback_data=ResellerCallback(action="list", id=0, page=1))
    builder.button(text="📦 My Orders", callback_data=ResellerCallback(action="orders", id=0, page=1))
    builder.button(text="⬅️ Back to Menu", callback_data=MenuCallback(action="home"))
    builder.adjust(2, 1)
    return builder.as_markup()


def reseller_orders_keyboard(page: int, pages: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    if page > 1:
        builder.button(text="⬅️ Prev", callback_data=ResellerCallback(action="orders", id=0, page=page - 1))
    if page < pages:
        builder.button(text="Next ➡️", callback_data=ResellerCallback(action="orders", id=0, page=page + 1))
    builder.button(text="🛒 Shop Now", callback_data=ResellerCallback(action="list", id=0, page=1))
    builder.button(text="⬅️ Back to Reseller Dashboard", callback_data=ResellerCallback(action="dashboard", id=0, page=1))
    if page > 1 and page < pages:
        builder.adjust(2, 1, 1)
    else:
        builder.adjust(1)
    return builder.as_markup()


def reseller_product_keyboard(product_id: int, page: int, in_stock: bool) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    if in_stock:
        builder.button(text="🛒 Buy Now", callback_data=ResellerCallback(action="buy", id=product_id, page=page))
    builder.button(text="🔙 Reseller Products", callback_data=ResellerCallback(action="list", id=0, page=page))
    builder.adjust(1)
    return builder.as_markup()


def reseller_checkout_keyboard(
    product_id: int,
    methods: list[dict[str, Any]],
    amount_usd: Decimal,
    page: int,
    stars_enabled: bool = False,
) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for method in methods:
        builder.button(text=_payment_label(method, amount_usd), callback_data=CheckoutMethodCallback(id=method["id"]))
    if stars_enabled:
        builder.button(
            text="⭐ Telegram Stars Pay",
            callback_data=CheckoutCallback(action="stars", id=product_id),
        )
    builder.button(text=f"💰 Pay with Balance - ${_money(amount_usd)}", callback_data=CheckoutCallback(action="balance", id=product_id))
    builder.button(text="🎟 Have a Coupon Code?", callback_data=CheckoutCallback(action="coupon", id=product_id))
    builder.button(text="🔙 Back", callback_data=ResellerCallback(action="detail", id=product_id, page=page))
    builder.adjust(1)
    return builder.as_markup()


def reseller_balance_confirm_keyboard(product_id: int, page: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="✅ Confirm Purchase", callback_data=CheckoutCallback(action="confirm_balance", id=product_id))
    builder.button(text="🔙 Cancel", callback_data=ResellerCallback(action="detail", id=product_id, page=page))
    builder.adjust(1)
    return builder.as_markup()
