from __future__ import annotations

from aiogram.fsm.state import State, StatesGroup


class DepositStates(StatesGroup):
    method = State()
    amount = State()
    confirm = State()
    txid = State()
    screenshot = State()
    note = State()


class SearchStates(StatesGroup):
    query = State()


class CouponStates(StatesGroup):
    code = State()


class CheckoutStates(StatesGroup):
    quantity = State()
    payment = State()
    direct_method = State()
    direct_txid = State()
    direct_screenshot = State()
    direct_note = State()
    coupon = State()


class ReviewStates(StatesGroup):
    rating = State()
    comment = State()


class TicketStates(StatesGroup):
    subject = State()
    category = State()
    message = State()
    reply = State()


class AdminStates(StatesGroup):
    product_search = State()
    order_search = State()
    stock_input = State()
    reseller_user = State()
    reseller_price = State()
    reseller_custom_user = State()
    reseller_custom_price = State()
    broadcast_content = State()
