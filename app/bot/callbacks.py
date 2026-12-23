from __future__ import annotations

from aiogram.filters.callback_data import CallbackData


class MenuCallback(CallbackData, prefix="menu"):
    action: str


class TransactionHistoryCallback(CallbackData, prefix="txh"):
    action: str
    page: int


class CategoryCallback(CallbackData, prefix="cat"):
    action: str
    id: int


class ProductCallback(CallbackData, prefix="prd"):
    action: str
    id: int


class CheckoutCallback(CallbackData, prefix="chk"):
    action: str
    id: int


class CheckoutMethodCallback(CallbackData, prefix="chm"):
    id: int


class DepositMethodCallback(CallbackData, prefix="dep"):
    id: int


class DepositAmountCallback(CallbackData, prefix="dam"):
    amount: str


class DepositActionCallback(CallbackData, prefix="dpa"):
    action: str


class DepositCopyCallback(CallbackData, prefix="dpc"):
    id: int


class AdminDepositCallback(CallbackData, prefix="atop"):
    action: str
    id: int


class OrderCallback(CallbackData, prefix="ord"):
    action: str
    id: int


class TicketCallback(CallbackData, prefix="tkt"):
    action: str
    id: int


class SpinRewardCallback(CallbackData, prefix="spn"):
    action: str
    id: int


class AdminMenuCallback(CallbackData, prefix="adm"):
    action: str
    id: int
    page: int


class ResellerCallback(CallbackData, prefix="rsl"):
    action: str
    id: int
    page: int


class StarsCallback(CallbackData, prefix="str"):
    action: str
    id: int
