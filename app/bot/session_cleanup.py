from __future__ import annotations

import logging
from typing import Any

from aiogram.fsm.context import FSMContext

from app.bot.states import CheckoutStates, DepositStates
from app.services.container import ServiceContainer

logger = logging.getLogger(__name__)


DEPOSIT_PAYMENT_STATES = {
    DepositStates.confirm.state,
    DepositStates.txid.state,
    DepositStates.screenshot.state,
    DepositStates.note.state,
}

DEPOSIT_NAVIGATION_STATES = {
    DepositStates.amount.state,
    DepositStates.method.state,
}

DIRECT_PAYMENT_STATES = {
    CheckoutStates.direct_screenshot.state,
    CheckoutStates.direct_txid.state,
    CheckoutStates.direct_note.state,
}


def is_payment_state(state_name: str | None) -> bool:
    return bool(
        state_name
        and (
            state_name in DEPOSIT_NAVIGATION_STATES
            or state_name in DEPOSIT_PAYMENT_STATES
            or state_name in DIRECT_PAYMENT_STATES
        )
    )


async def _cancel_direct_order(services: ServiceContainer, user_id: int, order_id: Any, reason: str) -> None:
    if not order_id:
        return
    await services.db.execute(
        """
        UPDATE orders
        SET status = 'cancelled',
            rejected_reason = COALESCE(rejected_reason, $3),
            updated_at = now()
        WHERE id = $1
          AND user_id = $2
          AND payment_source = 'direct'
          AND status IN ('pending', 'unpaid', 'awaiting_payment')
        """,
        int(order_id),
        user_id,
        reason,
    )
    await services.cache.delete_pattern(services.cache.key("orders", "history", user_id, "*"))
    await services.cache.delete(
        services.cache.key("user", "account_summary", user_id),
        services.cache.key("profile", user_id),
    )


async def cancel_unfinished_payment_session_if_any(
    state: FSMContext | None,
    db_user: dict | None,
    services: ServiceContainer,
    *,
    trigger: str,
) -> str | None:
    if state is None or not db_user:
        return None
    state_name = await state.get_state()
    if not is_payment_state(state_name):
        return None
    data = await state.get_data()

    if state_name in DEPOSIT_NAVIGATION_STATES:
        await state.clear()
        return "cleared"

    if state_name in DEPOSIT_PAYMENT_STATES:
        await services.deposits.cancel_pending_payment_reference(data.get("topup_id"), db_user["id"])
        await state.clear()
        logger.warning(
            "PAYMENT_SESSION_AUTO_CANCELLED user_id=%s flow=add_balance order_id=%s reason=abandoned_before_txid trigger=%s",
            db_user["id"],
            None,
            trigger,
        )
        return "cancelled"

    if state_name in DIRECT_PAYMENT_STATES:
        await _cancel_direct_order(
            services,
            db_user["id"],
            data.get("direct_order_id"),
            "Payment submission was abandoned before TXID/proof was submitted.",
        )
        await state.clear()
        logger.warning(
            "PAYMENT_SESSION_AUTO_CANCELLED user_id=%s flow=direct_purchase order_id=%s reason=abandoned_before_txid trigger=%s",
            db_user["id"],
            data.get("direct_order_id"),
            trigger,
        )
        return "cancelled"

    return None
