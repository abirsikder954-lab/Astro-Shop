from __future__ import annotations

import html
from decimal import Decimal
from typing import Any


DIVIDER = "━━━━━━━━━━━━━━━━━━━━"


def duration_label(days: int | None) -> str:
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


def stock_status(stock_count: int | None) -> str:
    return "✅ <b>Status: In Stock</b>" if int(stock_count or 0) > 0 else "❌ <b>Status: Out of Stock</b>"


def money(value: Any) -> Decimal:
    return Decimal(str(value or "0")).quantize(Decimal("0.01"))


class _SafeTemplateDict(dict[str, str]):
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


PAYMENT_MESSAGE_DEFAULTS: dict[str, str] = {
    "bot.payment.deposit_instruction_text": (
        "<b>{method_emoji} ADD BALANCE — {method}</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "├ 💎 <b>Amount:</b> <b>{amount} {currency}</b>\n"
        "└ 🆔 <b>Deposit:</b> <code>{deposit_id}</code>\n\n"
        "<b>💰 Send Payment To:</b>\n"
        "{method_emoji} <b>{method_label}:</b>\n"
        "<code>{address}</code>\n\n"
        "<b>📱 How to Pay</b>\n"
        "├ 1️⃣ Open {method} App → Pay\n"
        "├ 2️⃣ Send {amount} {currency} to the ID/number above\n"
        "├ 3️⃣ Copy your {transaction_label}\n"
        "└ 4️⃣ Tap ✅ Verify &amp; paste\n\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "├ ⏰ <b>Pay in 10 min</b>\n"
        "└ ✅ <b>Balance added after admin approval</b>"
    ),
    "bot.payment.direct_instruction_text": (
        "<b>{method_emoji} {method}</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "<b>📦 Order Summary</b>\n"
        "├ 🎮 <b>Product:</b> <b>{product}</b>\n"
        "├ ⏱ <b>Plan:</b> <b>{duration}</b>\n"
        "├ 💎 <b>Amount:</b> <b>{amount} {currency}</b>\n"
        "└ 🆔 <b>Order:</b> <code>{order_id}</code>\n\n"
        "<b>💰 Send Payment To:</b>\n"
        "{method_emoji} <b>{method_label}:</b>\n"
        "<code>{address}</code>\n\n"
        "<b>📱 How to Pay</b>\n"
        "├ 1️⃣ Open {method} App → Pay\n"
        "├ 2️⃣ Send {amount} {currency}\n"
        "├ 3️⃣ Copy your {transaction_label}\n"
        "└ 4️⃣ Tap ✅ Verify &amp; paste\n\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "├ ⏰ <b>Pay in 10 min</b>\n"
        "└ 🔑 <b>Auto-delivery after verification</b>"
    ),
    "bot.payment.enter_txid_text": (
        "🟡 <b>ENTER PAY ORDER ID</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "💰 <b>Amount:</b> <b>{amount}</b>\n"
        "🏦 <b>Method:</b> <b>{method}</b>\n\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "📝 Type or paste your Transaction ID below:\n\n"
        "⏰ Waiting for your input..."
    ),
    "bot.payment.proof_text": (
        "📸 <b>PAYMENT PROOF</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "To help our team verify your payment faster, you may upload a payment screenshot.\n\n"
        "Uploading a screenshot is optional."
    ),
    "bot.payment.upload_screenshot_text": (
        "📸 <b>UPLOAD PAYMENT SCREENSHOT</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "Please send your payment screenshot.\n\n"
        "Supported:\n"
        "✅ JPG\n"
        "✅ PNG\n"
        "✅ Telegram Photo\n\n"
        "💡 Make sure Transaction ID and Amount are visible.\n\n"
        "⏳ Waiting for image..."
    ),
    "bot.payment.deposit_submitted_text": (
        "🟡 <b>PAYMENT SUBMITTED</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "Your Add Balance request has been submitted successfully.\n\n"
        "📋 <b>Request Details</b>\n\n"
        "🆔 <b>Deposit:</b> <code>{deposit_id}</code>\n"
        "💰 <b>Amount:</b> <b>{amount}</b>\n"
        "🏦 <b>Method:</b> <b>{method}</b>\n"
        "🧾 <b>Transaction ID:</b> <code>{transaction_id}</code>\n\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "⏳ <b>Status:</b> <b>Pending Review</b>\n\n"
        "Our team will verify your payment and update your balance after approval.\n\n"
        "💡 Processing time may vary depending on payment method.\n\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "Thank you for choosing ASTRO SHOP."
    ),
    "bot.payment.direct_pending_text": (
        "🎉 <b>PAYMENT SUBMITTED</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "Your payment request has been submitted successfully.\n\n"
        "📋 <b>Order ID:</b> <code>{order_id}</code>\n"
        "💳 <b>Method:</b> <b>{method}</b>\n"
        "💰 <b>Amount:</b> <b>{amount}</b>\n"
        "🧾 <b>Transaction ID:</b> <code>{transaction_id}</code>\n\n"
        "⏳ <b>Status:</b> <b>Pending Review</b>\n\n"
        "Our team will review your payment shortly."
    ),
}


def payment_method_label(method_name: str) -> str:
    name = (method_name or "").casefold()
    if "binance" in name:
        return "Binance Pay ID"
    if "bkash" in name:
        return "bKash Number"
    if "nagad" in name:
        return "Nagad Number"
    if "rocket" in name:
        return "Rocket Number"
    if "upi" in name or "paytm" in name:
        return "UPI ID"
    if "usdt" in name or "trc20" in name or "bep20" in name:
        return "Wallet Address"
    return "Payment ID / Number"


def transaction_label(method_name: str) -> str:
    name = (method_name or "").casefold()
    if "binance" in name:
        return "Pay Order ID"
    if "usdt" in name or "trc20" in name or "bep20" in name:
        return "Transaction Hash"
    if "upi" in name or "paytm" in name:
        return "UTR / Transaction ID"
    return "Transaction ID"


def txid_prompt_parts(method_name: str) -> tuple[str, str, str]:
    name = (method_name or "").casefold()
    if "binance" in name:
        return (
            "🟡 ENTER PAY ORDER ID",
            "✍️ Type or paste your Pay Order ID below:",
            "💡 Binance → Pay → History → Copy Order ID",
        )
    if "bkash" in name:
        return (
            "🟡 ENTER TRANSACTION ID",
            "✍️ Type or paste your Transaction ID below:",
            "💡 bKash App → Transactions → Copy TrxID",
        )
    if "nagad" in name:
        return (
            "🟡 ENTER TRANSACTION ID",
            "✍️ Type or paste your Transaction ID below:",
            "💡 Nagad App → Transactions → Copy TrxID",
        )
    if "rocket" in name:
        return (
            "🟡 ENTER TRANSACTION ID",
            "✍️ Type or paste your Transaction ID below:",
            "💡 Rocket App → Statement → Copy TrxID",
        )
    if "trc20" in name:
        return (
            "🟡 ENTER TX HASH / TRANSACTION ID",
            "✍️ Type or paste your TX Hash below:",
            "💡 Wallet/Exchange → USDT TRC20 Transfer → Copy TX Hash",
        )
    if "bep20" in name:
        return (
            "🟡 ENTER TX HASH / TRANSACTION ID",
            "✍️ Type or paste your TX Hash below:",
            "💡 Wallet/Exchange → USDT BEP20 Transfer → Copy TX Hash",
        )
    if "usdt" in name:
        return (
            "🟡 ENTER TX HASH / TRANSACTION ID",
            "✍️ Type or paste your TX Hash below:",
            "💡 Wallet/Exchange → USDT Transfer → Copy TX Hash",
        )
    return (
        "🟡 ENTER TRANSACTION ID",
        "✍️ Type or paste your Transaction ID below:",
        "💡 Copy the transaction ID from your payment receipt.",
    )


def txid_prompt_text(
    *,
    method_name: str,
    amount: Any,
    reference_type: str,
    reference_id: Any,
) -> str:
    title, input_line, instruction = txid_prompt_parts(method_name)
    if reference_type == "order":
        ref_title = "📋 Order ID:"
    else:
        ref_title = "🧾 Deposit ID:"
    return (
        f"<b>{html.escape(title)}</b>\n"
        f"{DIVIDER}\n\n"
        f"<b>{ref_title}</b>\n"
        f"<code>{html.escape(str(reference_id or '-'))}</code>\n\n"
        f"💰 <b>Amount:</b> <b>{html.escape(str(amount or '-'))}</b>\n"
        f"🏦 <b>Method:</b> <b>{html.escape(str(method_name or '-'))}</b>\n\n"
        f"{DIVIDER}\n\n"
        f"{html.escape(input_line)}\n\n"
        f"{html.escape(instruction)}\n\n"
        f"{DIVIDER}\n"
        "⏰ <b>Waiting for your input...</b>"
    )


def _duplicate_status_note(status: str) -> str:
    normalized = (status or "").strip().casefold()
    if normalized in {"pending", "waiting_review", "awaiting_payment", "pending_payment"}:
        return "🕘 <b>Review Status</b>\nYour payment request is already in our system.\nPlease wait for admin review."
    if normalized in {"approved", "completed"}:
        return "✅ This transaction has already been approved."
    if normalized == "rejected":
        return "❌ This transaction was previously rejected.\nPlease contact support or submit a new valid TXID."
    return "🕘 <b>Review Status</b>\nYour payment request is already in our system.\nPlease wait for admin review."


def duplicate_txid_text(
    *,
    transaction_id: Any,
    method: Any,
    status: Any,
    same_user: bool,
) -> str:
    safe_txid = html.escape(str(transaction_id or "-"))
    safe_method = html.escape(str(method or "-"))
    safe_status = html.escape(str(status or "submitted"))
    if same_user:
        return (
            "<b>⚠️ TRANSACTION ID ALREADY SUBMITTED</b>\n"
            f"{DIVIDER}\n\n"
            "🧾 <b>Transaction ID:</b>\n"
            f"<code>{safe_txid}</code>\n\n"
            "💳 <b>Payment Method:</b>\n"
            f"<b>{safe_method}</b>\n\n"
            "📌 <b>Current Status:</b>\n"
            f"<b>{safe_status}</b>\n\n"
            f"{_duplicate_status_note(str(status or ''))}\n\n"
            f"{DIVIDER}\n"
            "✅ <b>No action is required from you now.</b>"
        )
    return (
        "<b>⛔ TRANSACTION ID ALREADY USED</b>\n"
        f"{DIVIDER}\n\n"
        "🧾 <b>Transaction ID:</b>\n"
        f"<code>{safe_txid}</code>\n\n"
        "💳 <b>Payment Method:</b>\n"
        f"<b>{safe_method}</b>\n\n"
        "📌 <b>Result</b>\n"
        "This transaction ID has already been submitted.\n\n"
        f"{DIVIDER}\n"
        "⚠️ <b>Please check your payment history and enter a valid transaction ID.</b>"
    )


def payment_session_cancelled_text() -> str:
    return (
        "<b>⚠️ PAYMENT SESSION CANCELLED</b>\n"
        f"{DIVIDER}\n\n"
        "Your payment submission was not completed.\n\n"
        "No payment request was sent to admin.\n"
        "No order was created or processed.\n\n"
        "You can start again anytime."
    )


def admin_rejection_text(reason: Any) -> str:
    return (
        "<b>❌ PAYMENT / ORDER REJECTED</b>\n"
        f"{DIVIDER}\n\n"
        "Your payment/order request has been rejected by admin.\n\n"
        "📌 <b>Reason:</b>\n"
        f"{html.escape(str(reason or 'Rejected by admin'))}\n\n"
        "Please contact support if you believe this is a mistake."
    )


def payment_method_emoji(method: Any) -> str:
    if isinstance(method, dict):
        emoji = str(method.get("emoji") or "").strip()
        name = str(method.get("name") or "")
    else:
        emoji = ""
        name = str(method or "")
    if emoji:
        return emoji
    lowered = name.casefold()
    if "bkash" in lowered:
        return "💗"
    if "nagad" in lowered:
        return "🟠"
    if "rocket" in lowered:
        return "🔵"
    if "binance" in lowered:
        return "🟡"
    if "usdt" in lowered:
        return "💎"
    if "upi" in lowered or "paytm" in lowered:
        return "🇮🇳"
    return "💳"


def payment_instruction_template(key: str, template: Any) -> str:
    default = PAYMENT_MESSAGE_DEFAULTS[key]
    text = str(template or "")
    old_markers = ("PAYMENT INSTRUCTIONS", "Address / Number", "ADDRESS / NUMBER")
    if key in {"bot.payment.deposit_instruction_text", "bot.payment.direct_instruction_text"}:
        if not text.strip() or any(marker in text for marker in old_markers):
            return default
    return text or default


def render_message_template(template: Any, **values: Any) -> str:
    safe_values = _SafeTemplateDict(
        {
            key: html.escape(str(value if value is not None else ""))
            for key, value in values.items()
        }
    )
    return str(template or "").format_map(safe_values)


def professional_static_text(value: Any) -> str:
    important_prefixes = (
        "ℹ️", "🚀", "🛡", "⚡", "🎧", "🔥", "💰", "💳",
        "📦", "🛒", "🎁", "🤝", "📞", "📌", "✅", "❌",
    )
    lines: list[str] = []
    for raw_line in str(value or "").splitlines():
        line = raw_line.strip()
        escaped = html.escape(raw_line)
        if line and (line.startswith(important_prefixes) or "ASTRO SHOP" in line or line.endswith(":")):
            lines.append(f"<b>{escaped}</b>")
        else:
            lines.append(escaped)
    return "\n".join(lines)


def license_key_lines(payload: str | None) -> str:
    if not payload:
        return "<b>Key:</b> Pending manual delivery"
    cleaned = payload.replace("\r", "\n").replace("---", "\n")
    keys = [line.strip() for line in cleaned.splitlines() if line.strip()]
    if not keys:
        return "<b>Key:</b> Pending manual delivery"
    return "\n".join(f"<b>Key:</b> <code>{html.escape(key)}</code>" for key in keys)


def purchase_success_text(
    *,
    product_name: str,
    duration_days: int | None,
    quantity: int,
    total_paid: Any,
    delivered_payload: str | None,
    payment_source: str,
    new_balance: Any | None = None,
    payment_method: str | None = None,
    transaction_id: str | None = None,
    variant_name: str | None = None,
) -> str:
    if payment_source == "direct":
        payment_block = (
            "💳 <b>Payment</b>\n"
            f"├ 🏦 <b>Method:</b> <b>{html.escape(payment_method or 'Direct Payment')}</b>\n"
            f"└ 🧾 <b>Transaction ID:</b> <code>{html.escape(transaction_id or '-')}</code>"
        )
    else:
        payment_block = (
            "💳 <b>Payment</b>\n"
            f"└ 💰 <b>New Balance:</b> <b>${money(new_balance)}</b>"
        )
    return (
        "<b>🎉 PURCHASE SUCCESSFUL!</b>\n"
        f"{DIVIDER}\n\n"
        "📦 <b>Order Details</b>\n"
        f"├ 📱 <b>Product:</b> <b>{html.escape(product_name)}</b>\n"
        f"├ ⏱ <b>Duration:</b> <b>{html.escape(variant_name) if variant_name else duration_label(duration_days)}</b>\n"
        f"├ 📦 <b>Quantity:</b> <b>{quantity}</b>\n"
        f"└ 💵 <b>Total Paid:</b> <b>${money(total_paid)}</b>\n\n"
        f"{payment_block}\n\n"
        f"{DIVIDER}\n\n"
        "🔑 <b>Your License Key(s):</b>\n\n"
        f"{license_key_lines(delivered_payload)}\n\n"
        f"{DIVIDER}\n\n"
        "💡 <i>Tap the keys above to copy all!</i>\n"
        "✅ <i>Thank you for your purchase!</i>"
    )


def reseller_order_success_text(
    *,
    product_name: str,
    duration_days: int | None,
    quantity: int,
    delivered_payload: str | None,
    variant_name: str | None = None,
) -> str:
    package = variant_name or duration_label(duration_days)
    payloads = [
        item.strip()
        for item in (delivered_payload or "").replace("\r", "").split("\n\n---\n\n")
        if item.strip()
    ]
    if not payloads:
        key_block = "🔑 <b>Key:</b> Pending manual delivery"
    elif len(payloads) == 1:
        key_block = f"🔑 <b>Key:</b> <code>{html.escape(payloads[0])}</code>"
    else:
        keys = "\n".join(
            f"{index}. <code>{html.escape(payload)}</code>"
            for index, payload in enumerate(payloads, start=1)
        )
        key_block = f"🔑 <b>Keys:</b>\n\n{keys}"
    return (
        "<b>✅ Order Successful!</b>\n\n"
        f"🎮 <b>Game:</b> <b>{html.escape(product_name)}</b>\n"
        f"⏳ <b>Duration:</b> <b>{html.escape(str(package))}</b>\n"
        f"📦 <b>Quantity:</b> <b>{quantity}</b>\n\n"
        f"{key_block}\n\n"
        "🙏 <b>Thank you for your purchase!</b>"
    )


def telegram_stars_success_text(
    *,
    product_name: str,
    duration_days: int | None,
    quantity: int,
    delivered_payload: str | None,
    variant_name: str | None = None,
) -> str:
    package = variant_name or duration_label(duration_days)
    return (
        "<b>✅ Payment Successful!</b>\n\n"
        f"🎮 <b>Game:</b> <b>{html.escape(product_name)}</b>\n"
        f"⏳ <b>Duration:</b> <b>{html.escape(str(package))}</b>\n"
        f"📦 <b>Quantity:</b> <b>{quantity}</b>\n\n"
        f"{license_key_lines(delivered_payload)}\n\n"
        "🙏 <b>Thank you for your purchase!</b>"
    )
